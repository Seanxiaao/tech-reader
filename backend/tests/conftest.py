"""Shared fixtures: a fake network, a fresh database, and article/feed HTML builders."""
from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone

import pytest

from reader import db
from reader.blobstore import LocalBlobStore
from reader.config import Settings
from reader.ingest.fetch import Fetcher, Response
from reader.ingest.pipeline import Pipeline

SENTENCES = [
    "Raft elects a leader by majority vote and uses terms to detect stale leaders.",
    "During a network partition the minority side cannot elect a leader, so it stops accepting writes.",
    "We measured commit latency across three regions and found the tail dominated by fsync.",
    "Batching log entries reduced p99 latency by roughly thirty percent under load.",
    "Snapshots bound recovery time but must be coordinated with ongoing compaction.",
    "The migration ran for six weeks with a dual-write phase and automated consistency checks.",
]


def paragraph(i: int, n: int = 5) -> str:
    return " ".join(SENTENCES[(i + k) % len(SENTENCES)] for k in range(n))


def article_html(title: str, n_paragraphs: int = 6, *, canonical: str | None = None,
                 published: str = "2026-11-20T10:00:00Z", lang: str = "en", extra_body: str = "") -> str:
    paras = "\n".join(f"<p>{paragraph(i)}</p>" for i in range(n_paragraphs))
    canon = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return textwrap.dedent(f"""\
        <html lang="{lang}"><head><title>{title} | Blog</title>{canon}
        <meta property="og:title" content="{title}">
        <meta property="og:description" content="{SENTENCES[0]}">
        <meta property="article:published_time" content="{published}">
        </head><body>
        <nav><a href="/">Home</a> <a href="/blog">Blog</a> <a href="/careers">Careers</a></nav>
        <article><h1>{title}</h1>{paras}
        <h2>Implementation</h2><pre><code>def elect(term):\n    return majority(term)</code></pre>
        {extra_body}</article>
        <footer><a href="/privacy">Privacy</a> <a href="/terms">Terms</a></footer>
        </body></html>""")


def teaser_html(title: str) -> str:
    return f"<html><head><title>{title}</title></head><body><p>{SENTENCES[0]}</p><a href='/more'>Read more</a></body></html>"


def rss(items: list[dict], *, title: str = "Test Feed") -> str:
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    parts = []
    for i, it in enumerate(items):
        pub = format_datetime(it.get("date", base - timedelta(days=i)))
        cats = "".join(f"<category><![CDATA[{c}]]></category>" for c in it.get("categories", []))
        content = f"<content:encoded><![CDATA[{it['content']}]]></content:encoded>" if it.get("content") else ""
        parts.append(f"<item><title>{it['title']}</title><link>{it['link']}</link><pubDate>{pub}</pubDate>"
                     f"<description>{it.get('summary', SENTENCES[0])}</description>{cats}{content}</item>")
    return (f'<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            f"<channel><title>{title}</title>{''.join(parts)}</channel></rss>")


@dataclass
class FakeNet:
    """url -> (status, body, headers) or a callable(url, headers) returning a Response."""
    routes: dict = field(default_factory=dict)
    redirects: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        final = self.redirects.get(url, url)
        route = self.routes.get(final)
        if route is None:
            if final.endswith("/robots.txt"):
                return Response(url=final, status=404, content=b"", headers={})
            return Response(url=final, status=404, content=b"not found", headers={})
        if callable(route):
            return route(final, headers)
        status, body, hdrs = (route + ({},))[:3] if isinstance(route, tuple) else (200, route, {})
        return Response(url=final, status=status, content=body.encode() if isinstance(body, str) else body,
                        headers={k.lower(): v for k, v in hdrs.items()})

    def fetched(self, url: str) -> int:
        return sum(1 for u, _ in self.calls if u == url)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, user_agent="TestReader/1.0", request_gap_seconds=2.0,
                    chatgpt_file=tmp_path / "chatgpt.json")


@pytest.fixture
def conn(settings):
    c = db.connect(settings.db_path)
    yield c
    c.close()


@pytest.fixture
def net():
    return FakeNet()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def pipeline(settings, conn, net, sleeps):
    clock = {"t": 0.0}

    def sleep(s):
        sleeps.append(s)
        clock["t"] += s

    fetcher = Fetcher(settings, conn, transport=net, sleep=sleep, clock=lambda: clock["t"])
    return Pipeline(settings, conn, fetcher, LocalBlobStore(settings.blob_dir))


def add_source(conn, slug, url, adapter="rss", config=None, tier="blog"):
    return db.upsert_source(conn, slug=slug, name=slug, adapter=adapter, tier=tier, url=url, config=config or {})
