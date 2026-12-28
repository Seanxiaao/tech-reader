"""Serve the built reader on a throwaway library made of fake articles, for the browser tests."""
import re
import sys
import tempfile
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "tests"))
from conftest import FakeNet, add_source, article_html, paragraph, rss  # noqa: E402

from reader import db  # noqa: E402
from reader.api import create_app  # noqa: E402
from reader.blobstore import LocalBlobStore  # noqa: E402
from reader.chatgpt import LLMError  # noqa: E402
from reader.config import Settings  # noqa: E402
from reader.ingest.fetch import Fetcher  # noqa: E402
from reader.ingest.pipeline import Pipeline  # noqa: E402

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100"><rect width="300" height="100" fill="teal"/></svg>'
RICH = f"""<h2>Details</h2><p>Energy is $E = mc^2$ here 😀, and see <a href="/raft">Raft</a>.</p>
<p>$$\\sum_{{i=1}}^n x_i$$</p><ol start="3"><li>third</li><li>fourth<ul><li>nested</li></ul></li></ol>
<figure><img src="/pic.svg"><figcaption>A teal box</figcaption></figure><p>{paragraph(2)}</p>"""


class FakeModel:
    ready = True

    def model(self) -> str:
        return "fake"

    def answer(self, instructions: str, messages: list[dict], *, model: str = "", effort: str = ""):
        if model:  # a translation
            for n, text in re.findall(r"^(\d+)\| (.*)$", messages[0]["content"], re.M):
                time.sleep(0.03)
                yield f"{n}| 译：{text}\n"
            return
        question = messages[-1]["content"]
        if question == "fail":
            raise LLMError("limit", "used up")
        for piece in ("因为 **Raft** ", "只有一个 `leader`。<img src=x onerror=alert(1)>", f"\n\n你问的是：{question}"):
            time.sleep(0.15)
            yield piece


def main(port: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(data_dir=Path(tmp), user_agent="test", first_run_limit=100)
        conn = db.connect(settings.db_path)
        net = FakeNet()
        for slug, n in (("alpha", 60), ("beta", 2)):
            add_source(conn, slug, f"https://{slug}.test/feed")
            posts = [{"title": f"{slug.title()} post {i}", "link": f"https://{slug}.test/{i}"} for i in range(n)]
            net.routes[f"https://{slug}.test/feed"] = rss(posts)
            for i, p in enumerate(posts):
                rich = article_html(p["title"], 12, extra_body=RICH).replace("</head>", '<script src="katex.js"></script></head>')
                net.routes[p["link"]] = rich if i == 0 else article_html(p["title"])
            net.routes[f"https://{slug}.test/pic.svg"] = SVG
        net.routes["https://extra.test/new"] = article_html("Imported by hand")
        Pipeline(settings, conn, Fetcher(settings, conn, net, sleep=lambda s: None), LocalBlobStore(settings.blob_dir)).run()
        uvicorn.run(create_app(settings, transport=net, sleep=lambda s: None, model=FakeModel()), port=port, log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]))
