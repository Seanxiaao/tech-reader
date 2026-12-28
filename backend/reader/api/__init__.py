"""HTTP API over reader.service. Runs on this computer (or a private network) without a login,
so it must not be usable by other websites open in the same browser: see `_guard`."""
import json
import sqlite3
import threading
import time
from typing import Annotated, Callable, Iterator, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field

from reader import ask, db, service, translate
from reader.blobstore import LocalBlobStore
from reader.chatgpt import ChatGPT, LLMError
from reader.config import Settings
from reader.ingest.fetch import Fetcher, FetchError, Transport
from reader.ingest.images import download_images
from reader.ingest.pipeline import Pipeline, arxiv_id

# Articles are other people's HTML. It is cleaned when stored; this is the second line of defence.
# Inline styles are needed by KaTeX, remote images by articles whose download failed.
CSP = ("default-src 'self'; img-src 'self' data: https: http:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class HighlightIn(BaseModel):
    paragraph_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1)
    note: str | None = Field(None, max_length=20_000)


class PassageIn(BaseModel):
    paragraph_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1)


class QuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class FirstQuestionIn(QuestionIn):
    parts: list[PassageIn] = Field(min_length=1, max_length=50)


class NoteIn(BaseModel):
    note: str | None = Field(max_length=20_000)


class ImportIn(BaseModel):
    url: str | None = None
    arxiv_id: str | None = None


class EventIn(BaseModel):
    id: str = Field(min_length=8, max_length=64)
    item_id: str
    type: Literal[service.CLIENT_EVENTS]
    ts: AwareDatetime
    value: dict[str, float] = {}


# Kind of device ("mac", "iphone"), recorded with every event (E-2). Beacons can't set headers,
# so /events takes it in the body.
Device = Annotated[str | None, Header(alias="X-Reader-Device", max_length=20)]


class EventsIn(BaseModel):
    events: list[EventIn] = Field(max_length=500)
    device: str | None = Field(None, max_length=20)


class Lines(StreamingResponse):
    """JSON lines from a generator that is closed as soon as the reader goes away. Otherwise it would
    stay suspended with its locks and its request to the model."""

    def __init__(self, lines: Iterator[str]) -> None:
        super().__init__(lines, media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
        self.lines = lines

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.lines.close()


def create_app(settings: Settings, transport: Transport | None = None,
               sleep: Callable[[float], None] = time.sleep, model: ask.Model | None = None) -> FastAPI:
    """`transport`, `sleep` and `model` replace the network, the waiting and the LLM in tests."""
    llm = model or ChatGPT(settings.chatgpt_file, settings.chatgpt_model)
    db.connect(settings.db_path).close()                     # creates the schema if needed
    blobs = LocalBlobStore(settings.blob_dir)
    importing = threading.Lock()                             # one import at a time keeps fetching polite
    fetching_images = threading.Lock()
    translating = threading.Lock()

    def connection() -> Iterator[sqlite3.Connection]:
        conn = db.open_connection(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(connection)]
    api = APIRouter(prefix="/api")

    # ---------- reading ----------

    @api.get("/items")
    def list_items(conn: Conn, state: Literal[service.STATES] | None = None, source: str | None = None,
                   tier: str | None = None, lang: str | None = None, starred: bool | None = None,
                   cursor: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
        return service.list_items(conn, settings, state=state, source=source, tier=tier, lang=lang,
                                  starred=starred, cursor=cursor, limit=limit)

    @api.get("/counts")
    def counts(conn: Conn) -> dict:
        return service.counts(conn, settings)

    @api.get("/items/{item_id}")
    def get_item(conn: Conn, item_id: str) -> dict:
        item = service.get_item(conn, settings, item_id)
        return {**item, "chats": ask.list_chats(conn, item_id), **translate.stored(conn, item_id, item["content_html"])}

    @api.get("/sources")
    def sources(conn: Conn) -> list[dict]:
        return service.list_sources(conn)

    @api.get("/search")
    def search(conn: Conn, q: Annotated[str, Query(max_length=200)],
               limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
        return service.search(conn, settings, q, limit)

    @api.get("/images/{image_id}")
    def image(conn: Conn, image_id: str) -> Response:
        row = service.get_image(conn, image_id)
        return Response(blobs.get(row["blob_key"]), media_type=row["content_type"], headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})   # SVG can hold scripts

    # ---------- actions ----------

    @api.post("/items/{item_id}/highlights", status_code=201)
    def add_highlight(conn: Conn, item_id: str, body: HighlightIn, device: Device = None) -> dict:
        return service.add_highlight(conn, item_id, **body.model_dump(), device=device)

    @api.get("/ask")
    def can_ask() -> dict:
        try:
            return {"ready": llm.ready}
        except LLMError:
            return {"ready": False}

    @api.post("/items/{item_id}/ask")
    def ask_first(conn: Conn, item_id: str, body: FirstQuestionIn, device: Device = None) -> StreamingResponse:
        return answer(conn, ask.open_chat(conn, item_id, [p.model_dump() for p in body.parts]), body.question, device)

    @api.post("/items/{item_id}/translate")
    def translate_item(conn: Conn, item_id: str) -> StreamingResponse:
        """One JSON object per line: {"pid", "html"} for each block, then {"done"} or {"error"}."""
        service.get_item(conn, settings, item_id)            # 404 before the stream starts

        def lines() -> Iterator[str]:
            own = db.open_connection(settings.db_path)
            try:
                with translating:                            # a second device waits, then finds it stored
                    for pid, done in translate.run(own, llm, item_id, settings.translate_model):
                        yield json.dumps({"pid": pid, "html": done}) + "\n"
                yield json.dumps({"done": True, **translate.stored(own, item_id, service.get_item(own, settings, item_id)["content_html"])}) + "\n"
            except LLMError as e:
                yield json.dumps({"error": e.code, "detail": str(e)}) + "\n"
            finally:
                own.close()

        return Lines(lines())

    @api.post("/chats/{chat_id}/ask")
    def ask_more(conn: Conn, chat_id: str, body: QuestionIn, device: Device = None) -> StreamingResponse:
        return answer(conn, ask.load_chat(conn, chat_id), body.question, device)

    @api.post("/chats/{chat_id}/delete", status_code=204)
    def delete_chat(conn: Conn, chat_id: str) -> None:
        ask.delete_chat(conn, chat_id)

    def answer(conn: sqlite3.Connection, chat: dict, question: str, device: str | None) -> StreamingResponse:
        """One JSON object per line: {"delta"} many times, then {"chat"} once stored, or {"error"}."""
        messages = ask.prompt(conn, chat, question)

        def lines() -> Iterator[str]:
            said: list[str] = []
            try:
                for piece in llm.answer(ask.INSTRUCTIONS, messages):
                    said.append(piece)
                    yield json.dumps({"delta": piece}) + "\n"
                text, name = "".join(said).strip(), llm.model()
                if not text:
                    raise LLMError("refused", "the model gave no answer")
            except LLMError as e:
                yield json.dumps({"error": e.code, "detail": str(e)}) + "\n"
                return
            own = db.open_connection(settings.db_path)       # the request's connection may be closed by now
            try:
                yield json.dumps({"chat": ask.save(own, chat, question, text, name, device)}) + "\n"
            finally:
                own.close()

        return Lines(lines())

    @api.post("/items/{item_id}/{action}")
    def act(conn: Conn, item_id: str, action: Literal[service.ACTIONS], device: Device = None) -> dict:
        return service.act(conn, settings, item_id, action, device=device)

    @api.post("/highlights/{highlight_id}/edit-note")
    def edit_note(conn: Conn, highlight_id: str, body: NoteIn) -> dict:
        return service.edit_note(conn, highlight_id, body.note)

    @api.post("/highlights/{highlight_id}/delete", status_code=204)
    def delete_highlight(conn: Conn, highlight_id: str) -> None:
        service.delete_highlight(conn, highlight_id)

    @api.post("/events")
    def events(conn: Conn, body: EventsIn) -> dict:
        return {"added": service.add_events(conn, [{**e.model_dump(), "device": body.device} for e in body.events])}

    @api.post("/import")
    def import_article(conn: Conn, body: ImportIn, later: BackgroundTasks) -> dict:
        """Slow: it fetches the page politely before answering. Images follow in the background."""
        target = (body.url or body.arxiv_id or "").strip()
        if bool(body.url) == bool(body.arxiv_id):
            raise service.Invalid("give either url or arxiv_id")
        if body.arxiv_id and not arxiv_id(target):
            raise service.Invalid("not an arXiv ID; it looks like 2305.20050")
        if body.url and (urlsplit(target).scheme not in ("http", "https") or not urlsplit(target).hostname):
            raise service.Invalid("not a web address")
        with importing:
            try:
                pipeline = Pipeline(settings, conn, Fetcher(settings, conn, transport, sleep), blobs)
                status, item_id = pipeline.import_url(target)
            except FetchError as e:
                raise HTTPException(502, f"could not fetch the page: {e}") from e
        later.add_task(fetch_images)
        return {"status": status, "item": service.get_summary(conn, settings, item_id)}

    def fetch_images() -> None:
        conn = db.open_connection(settings.db_path)
        try:
            with fetching_images:
                download_images(conn, Fetcher(settings, conn, transport, sleep), blobs)
        finally:
            conn.close()

    # ---------- app ----------

    app = FastAPI(title="Tech reader", docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.include_router(api)

    @app.exception_handler(service.NotFound)
    def not_found(_: Request, e: service.NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, 404)

    @app.exception_handler(service.Invalid)
    def invalid(_: Request, e: service.Invalid) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, 422)

    if (settings.web_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=settings.web_dir, html=True))
    else:
        @app.get("/")
        def not_built() -> PlainTextResponse:
            return PlainTextResponse("The web reader is not built yet: cd web && npm ci && npm run build", 503)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        problem = _guard(request, settings)
        response = JSONResponse({"detail": problem}, 403) if problem else await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        if request.url.path.startswith("/assets/"):          # file names change with their content
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    return app


def _guard(request: Request, settings: Settings) -> str | None:
    """Why a request is refused, or None.

    Host: another site can point its own name at 127.0.0.1 (DNS rebinding), but then that name
    is in the Host header. Origin and JSON: another site can send forms here, but not without its
    own Origin, nor as JSON without a CORS permission that we never give.
    """
    host = request.headers.get("host", "").lower()
    if (urlsplit(f"//{host}").hostname or "") not in {"localhost", "127.0.0.1", "::1", *settings.allowed_hosts}:
        return "unknown host; add it to READER_ALLOWED_HOSTS"
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc.lower() != host:
            return "cross-site request"
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return "writes must be sent as application/json"
    return None
