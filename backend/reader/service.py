"""What the reader can do with stored articles: list, read, file, highlight, search, log events.

Plain functions over a connection. The HTTP layer only checks parameters and calls these, so
another caller (a voice agent, phase 3) can use the same actions.
"""
from __future__ import annotations

import base64
import binascii
import html
import json
import re
import sqlite3
from datetime import datetime, timezone

from reader import db
from reader.config import Settings
from reader.ingest.normalize import WORDS_PER_MINUTE


class NotFound(Exception):
    pass


class Invalid(Exception):
    """The request can't be carried out as asked; the message says why."""


STATES = ("inbox", "later", "read", "archived")
CLIENT_EVENTS = ("impression", "open", "open_original", "read_tick")
MAX_TICK_MS = 60_000

# action -> (column, value, event type)
_ACTIONS = {
    "archive": ("state", "archived", "archive"),
    "later": ("state", "later", "later"),
    "inbox": ("state", "inbox", "inbox"),
    "mark-read": ("state", "read", "finished"),
    "star": ("starred", 1, "star"),
    "unstar": ("starred", 0, "unstar"),
}
ACTIONS = tuple(_ACTIONS)

_LIST_COLUMNS = """id, url, title, author, summary, published_at, sort_at, content_source, word_count, lang,
                   external_id, starred, state, source_slug, source_name, tier, scroll"""


def _items(settings: Settings) -> tuple[str, dict]:
    """A CTE `v`: live items with their source, and `state` as the reader shows it.

    "Finished" is worked out here from raw read_tick events and never stored: far enough down
    the page and enough active time. An unfiled item that is finished counts as read. Moving an
    item back to the inbox starts the count again, or it would jump straight back to "read".
    """
    sql = """WITH back AS (SELECT item_id, MAX(ts) ts FROM events WHERE type = 'inbox' GROUP BY item_id),
      ticks AS (
        SELECT e.item_id, SUM(json_extract(e.value_json, '$.active_ms')) / 1000.0 secs,
               MAX(json_extract(e.value_json, '$.scroll')) scroll
        FROM events e LEFT JOIN back b ON b.item_id = e.item_id
        WHERE e.type = 'read_tick' AND (b.ts IS NULL OR e.ts > b.ts) GROUP BY e.item_id),
      v AS (
        SELECT i.id, i.url, i.title, i.author, i.summary, i.published_at, i.content_source, i.word_count, i.lang,
               i.external_id, i.starred, i.content_html, i.content_text, s.slug source_slug, s.name source_name,
               s.tier, COALESCE(i.published_at, i.discovered_at) sort_at, COALESCE(t.scroll, 0) scroll,
               CASE WHEN i.state IN ('inbox', 'later') AND i.word_count > 0
                     AND t.scroll >= CASE WHEN s.tier = 'paper' OR i.external_id LIKE 'arXiv:%'
                                          THEN :scroll_paper ELSE :scroll_blog END
                     AND t.secs >= MAX(:min_secs, :share * i.word_count * 60.0 / :wpm)
                    THEN 'read' ELSE i.state END state
        FROM items i JOIN sources s ON s.id = i.source_id LEFT JOIN ticks t ON t.item_id = i.id
        WHERE i.deleted_at IS NULL) """
    return sql, {"scroll_paper": settings.finished_scroll_paper, "scroll_blog": settings.finished_scroll_blog,
                 "min_secs": settings.finished_min_seconds, "share": settings.finished_time_share,
                 "wpm": WORDS_PER_MINUTE}


# ---------- reading ----------

def list_items(conn: sqlite3.Connection, settings: Settings, *, state: str | None = None, source: str | None = None,
               tier: str | None = None, lang: str | None = None, starred: bool | None = None,
               cursor: str | None = None, limit: int = 50) -> dict:
    """Newest first. `next_cursor` is None on the last page."""
    cte, args = _items(settings)
    where = ["1"]
    for column, value in (("state", state), ("source_slug", source), ("tier", tier), ("lang", lang),
                          ("starred", None if starred is None else int(starred))):
        if value is not None:
            where.append(f"{column} = :{column}")
            args[column] = value
    if cursor:
        args["at"], args["after"] = _decode_cursor(cursor)
        where.append("(sort_at, id) < (:at, :after)")
    args["n"] = limit + 1
    rows = conn.execute(f"{cte} SELECT {_LIST_COLUMNS} FROM v WHERE {' AND '.join(where)} "
                        "ORDER BY sort_at DESC, id DESC LIMIT :n", args).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [_item(r) for r in rows],
            "next_cursor": _encode_cursor(rows[-1]["sort_at"], rows[-1]["id"]) if more else None}


def counts(conn: sqlite3.Connection, settings: Settings) -> dict[str, int]:
    cte, args = _items(settings)
    found = {r["state"]: r["n"] for r in conn.execute(f"{cte} SELECT state, COUNT(*) n FROM v GROUP BY state", args)}
    starred = conn.execute("SELECT COUNT(*) FROM items WHERE starred = 1 AND deleted_at IS NULL").fetchone()[0]
    return {**{s: found.get(s, 0) for s in STATES}, "starred": starred}


def get_item(conn: sqlite3.Connection, settings: Settings, item_id: str) -> dict:
    cte, args = _items(settings)
    row = conn.execute(f"{cte} SELECT {_LIST_COLUMNS}, content_html FROM v WHERE id = :id",
                       {**args, "id": item_id}).fetchone()
    if row is None:
        raise NotFound("no such item")
    marks = conn.execute("""SELECT h.* FROM highlights h LEFT JOIN paragraphs p
                              ON p.item_id = h.item_id AND p.pid = h.paragraph_id
                            WHERE h.item_id = ? AND h.deleted_at IS NULL ORDER BY p.idx, h.start_offset""",
                         (item_id,)).fetchall()
    return {**_item(row), "content_html": _local_images(conn, row["content_html"]),
            "highlights": [_highlight(m) for m in marks]}


def list_sources(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("""SELECT s.slug, s.name, s.tier, s.enabled, COUNT(i.id) items FROM sources s
                           LEFT JOIN items i ON i.source_id = s.id AND i.deleted_at IS NULL
                           WHERE s.deleted_at IS NULL GROUP BY s.id HAVING s.enabled OR items
                           ORDER BY s.name COLLATE NOCASE""").fetchall()
    return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


_IMG_SRC = re.compile(r'(<img\b[^>]*?\ssrc=")([^"]*)(")')


def _local_images(conn: sqlite3.Connection, content: str | None) -> str | None:
    """Point images we have a copy of at that copy; the rest keep their original address."""
    if not content:
        return content
    urls = {html.unescape(m[2]) for m in _IMG_SRC.finditer(content)}
    found = conn.execute(f"""SELECT url, id FROM images WHERE status = 'ok' AND deleted_at IS NULL
                             AND url IN (SELECT value FROM json_each(?))""", (json.dumps(list(urls)),))
    local = {r["url"]: f"/api/images/{r['id']}" for r in found}
    return _IMG_SRC.sub(lambda m: m[1] + local.get(html.unescape(m[2]), m[2]) + m[3]
                        if html.unescape(m[2]) in local else m[0], content)


def get_image(conn: sqlite3.Connection, image_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM images WHERE id = ? AND status = 'ok' AND deleted_at IS NULL",
                       (image_id,)).fetchone()
    if row is None:
        raise NotFound("no such image")
    return row


# ---------- actions ----------

def act(conn: sqlite3.Connection, settings: Settings, item_id: str, action: str, *, device: str | None = None) -> dict:
    """File or star an item, and log it. Repeating an action changes nothing and logs nothing."""
    column, value, event = _ACTIONS[action]
    with db.tx(conn):
        before = conn.execute(f"SELECT {column} FROM items WHERE id = ? AND deleted_at IS NULL",
                              (item_id,)).fetchone()
        if before is None:
            raise NotFound("no such item")
        # "inbox" is always logged: it also resets an item that is only computed as read.
        if before[0] != value or action == "inbox":
            conn.execute(f"UPDATE items SET {column} = ?, updated_at = ? WHERE id = ?", (value, db.now_iso(), item_id))
            log_event(conn, item_id, event, {"manual": True} if event == "finished" else {}, device)
    return get_summary(conn, settings, item_id)


def get_summary(conn: sqlite3.Connection, settings: Settings, item_id: str) -> dict:
    cte, args = _items(settings)
    return _item(conn.execute(f"{cte} SELECT {_LIST_COLUMNS} FROM v WHERE id = :id", {**args, "id": item_id}).fetchone())


def check_passage(conn: sqlite3.Connection, item_id: str, paragraph_id: str, start: int, end: int, text: str) -> None:
    """Offsets are Unicode code points in the paragraph's text. The quoted text must match, so a
    client that counts differently fails here instead of storing something in the wrong place."""
    row = conn.execute("""SELECT p.text FROM paragraphs p JOIN items i ON i.id = p.item_id
                          WHERE p.item_id = ? AND p.pid = ? AND i.deleted_at IS NULL""",
                       (item_id, paragraph_id)).fetchone()
    if row is None:
        raise NotFound("no such paragraph")
    if not 0 <= start < end <= len(row["text"]) or row["text"][start:end] != text:
        raise Invalid("the text does not match the paragraph at these offsets")


def add_highlight(conn: sqlite3.Connection, item_id: str, *, paragraph_id: str, start: int, end: int, text: str,
                  note: str | None = None, device: str | None = None) -> dict:
    with db.tx(conn):
        check_passage(conn, item_id, paragraph_id, start, end, text)
        hid, ts = db.new_id(), db.now_iso()
        conn.execute("""INSERT INTO highlights (id, item_id, paragraph_id, start_offset, end_offset, text, note,
                        created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                     (hid, item_id, paragraph_id, start, end, text, note or None, ts, ts))
        log_event(conn, item_id, "highlight", {"highlight_id": hid}, device)
    return _highlight(_live_highlight(conn, hid))


def edit_note(conn: sqlite3.Connection, highlight_id: str, note: str | None) -> dict:
    _live_highlight(conn, highlight_id)
    conn.execute("UPDATE highlights SET note = ?, updated_at = ? WHERE id = ?",
                 (note or None, db.now_iso(), highlight_id))
    return _highlight(_live_highlight(conn, highlight_id))


def delete_highlight(conn: sqlite3.Connection, highlight_id: str) -> None:
    _live_highlight(conn, highlight_id)
    ts = db.now_iso()
    conn.execute("UPDATE highlights SET deleted_at = ?, updated_at = ? WHERE id = ?", (ts, ts, highlight_id))


def _live_highlight(conn: sqlite3.Connection, highlight_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM highlights WHERE id = ? AND deleted_at IS NULL", (highlight_id,)).fetchone()
    if row is None:
        raise NotFound("no such highlight")
    return row


# ---------- events ----------

def add_events(conn: sqlite3.Connection, events: list[dict]) -> int:
    """Append raw events. The client makes the ids, so sending a batch twice is harmless.
    Events for unknown items are skipped rather than failing the batch. Returns how many were new."""
    added = 0
    with db.tx(conn):
        for e in events:
            value = e.get("value") or {}
            if e["type"] == "read_tick":
                value = {"active_ms": max(0, min(int(value.get("active_ms") or 0), MAX_TICK_MS)),
                         "scroll": max(0.0, min(float(value.get("scroll") or 0), 1.0))}
            added += conn.execute(
                """INSERT OR IGNORE INTO events (id, item_id, type, value_json, device, ts)
                   SELECT ?, id, ?, ?, ?, ? FROM items WHERE id = ?""",
                (e["id"], e["type"], json.dumps(value, sort_keys=True), e.get("device"),
                 e["ts"].astimezone(timezone.utc).isoformat(timespec="milliseconds"), e["item_id"])).rowcount
    return added


def log_event(conn: sqlite3.Connection, item_id: str, kind: str, value: dict, device: str | None) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    conn.execute("INSERT INTO events (id, item_id, type, value_json, device, ts) VALUES (?,?,?,?,?,?)",
                 (db.new_id(), item_id, kind, json.dumps(value, sort_keys=True), device, ts))


# ---------- search ----------

_CJK_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def search(conn: sqlite3.Connection, settings: Settings, query: str, limit: int = 50) -> dict:
    """Articles whose title or text has every word, best match first, and matching highlights.
    In snippets, matches are between \\x02 and \\x03."""
    words = query.split()[:10]
    if not words:
        return {"items": [], "highlights": []}
    cte, args = _items(settings)
    args["n"] = limit
    if _CJK_CHAR.search(query):                              # FTS5's tokenizer doesn't split Chinese
        likes = []
        for i, w in enumerate(words):
            args[f"w{i}"] = _like(w)
            likes.append(f"(title LIKE :w{i} ESCAPE '\\' OR COALESCE(content_text, summary, '') LIKE :w{i} ESCAPE '\\')")
        rows = conn.execute(f"""{cte} SELECT {_LIST_COLUMNS}, COALESCE(content_text, summary, '') body FROM v
                                WHERE {' AND '.join(likes)} ORDER BY sort_at DESC LIMIT :n""", args).fetchall()
        items = [{**_item(r), "snippet": _snippet(r["body"], words[0])} for r in rows]
    else:
        # Quoted, so punctuation in "c++" or "p99:" is not FTS5 syntax. The last word may be unfinished.
        terms = ['"' + w.replace('"', '""') + '"' for w in words if re.search(r"\w", w)]
        if not terms:
            return {"items": [], "highlights": []}
        args["q"] = " ".join(terms) + "*"
        rows = conn.execute(f"""{cte}, hit AS MATERIALIZED (
              SELECT item_id, bm25(items_fts, 0, 5.0, 1.0) score,
                     snippet(items_fts, 2, char(2), char(3), ' … ', 24) snippet
              FROM items_fts WHERE items_fts MATCH :q ORDER BY score LIMIT :n)
            SELECT {_LIST_COLUMNS}, snippet FROM hit JOIN v ON v.id = hit.item_id ORDER BY score""", args).fetchall()
        items = [{**_item(r), "snippet": r["snippet"]} for r in rows]

    likes = " AND ".join(["(h.text LIKE ? ESCAPE '\\' OR COALESCE(h.note, '') LIKE ? ESCAPE '\\')"] * len(words))
    marks = conn.execute(f"""SELECT h.*, i.title FROM highlights h JOIN items i ON i.id = h.item_id
                             WHERE h.deleted_at IS NULL AND i.deleted_at IS NULL AND {likes}
                             ORDER BY h.created_at DESC LIMIT ?""",
                         (*(p for w in words for p in (_like(w), _like(w))), limit)).fetchall()
    return {"items": items, "highlights": [{**_highlight(m), "title": m["title"]} for m in marks]}


def _like(word: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"


def _snippet(body: str, word: str, around: int = 60) -> str:
    at = body.lower().find(word.lower())
    if at < 0:
        return body[:2 * around]
    end = at + len(word)
    head = "… " if at > around else ""
    return f"{head}{body[max(0, at - around):at]}\x02{body[at:end]}\x03{body[end:end + around]}"


# ---------- shapes ----------

def _item(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"], "url": r["url"], "title": r["title"], "author": r["author"], "summary": _plain(r["summary"]),
        "published_at": r["published_at"], "source": {"slug": r["source_slug"], "name": r["source_name"]},
        "tier": r["tier"], "lang": r["lang"], "external_id": r["external_id"], "state": r["state"],
        "starred": bool(r["starred"]), "has_full_text": r["content_source"] != "summary_only",
        "minutes": max(1, round(r["word_count"] / WORDS_PER_MINUTE)) if r["word_count"] else None,
        "progress": round(r["scroll"], 3),
    }


def _plain(summary: str | None) -> str | None:
    """Feeds put HTML in summaries; the client shows them as text."""
    if not summary:
        return None
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", summary)).split())
    return text[:600] or None


def _highlight(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "item_id": r["item_id"], "paragraph_id": r["paragraph_id"], "start": r["start_offset"],
            "end": r["end_offset"], "text": r["text"], "note": r["note"], "created_at": r["created_at"]}


def _encode_cursor(at: str, item_id: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([at, item_id]).encode()).decode()


def _decode_cursor(cursor: str) -> tuple[str, str]:
    try:
        at, item_id = json.loads(base64.urlsafe_b64decode(cursor))
        return str(at), str(item_id)
    except (ValueError, TypeError, binascii.Error):
        raise Invalid("bad cursor") from None
