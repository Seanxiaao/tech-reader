"""discover -> fetch original -> store raw HTML -> extract -> validate -> normalize -> store.

One source failing never stops the others; one article failing never stops its source.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from reader import db
from reader.blobstore import BlobStore, content_key
from reader.config import Settings
from reader.ingest import extract as ex
from reader.ingest.adapters import Discovered, get_adapter
from reader.ingest.fetch import Fetcher
from reader.ingest.normalize import normalize, word_count
from reader.ingest.urls import normalize_url

log = logging.getLogger("reader.ingest")


@dataclass
class SourceReport:
    slug: str
    ok: bool
    discovered: int = 0
    added: int = 0
    duplicates: int = 0
    skipped_first_run: int = 0
    failed: int = 0
    not_modified: bool = False
    error: str | None = None
    statuses: dict[str, int] = field(default_factory=dict)   # extraction_status -> count


class Pipeline:
    def __init__(self, settings: Settings, conn: sqlite3.Connection, fetcher: Fetcher, blobs: BlobStore) -> None:
        self.settings = settings
        self.conn = conn
        self.fetcher = fetcher
        self.blobs = blobs

    # ---------- scheduling ----------

    def due_sources(self, now: datetime | None = None) -> list[sqlite3.Row]:
        now = now or datetime.now(timezone.utc)
        out = []
        for s in db.list_sources(self.conn):
            if s["adapter"] == "manual":
                continue
            last = s["last_fetched_at"]
            if not last or datetime.fromisoformat(last) + timedelta(minutes=s["fetch_interval_min"]) <= now:
                out.append(s)
        return out

    def run(self, slugs: list[str] | None = None, *, force: bool = False) -> list[SourceReport]:
        if slugs:
            rows = [r for r in (db.source_by_slug(self.conn, s) for s in slugs) if r]
        else:
            rows = db.list_sources(self.conn) if force else self.due_sources()
        return [self.run_source(r) for r in rows if r["adapter"] != "manual"]

    # ---------- one source ----------

    def run_source(self, row: sqlite3.Row) -> SourceReport:
        source = {**dict(row), "config": json.loads(row["config_json"])}
        report = SourceReport(slug=row["slug"], ok=False)
        try:
            found = get_adapter(row["adapter"]).discover(source, self.fetcher)
        except Exception as e:
            report.error = f"discover failed: {e}"
            log.warning("%s: %s", row["slug"], report.error)
            db.mark_source_result(self.conn, row["id"], ok=False, error=report.error)
            return report

        if found is None:                                   # HTTP 304: nothing new
            report.ok = report.not_modified = True
            db.mark_source_result(self.conn, row["id"], ok=True)
            return report

        report.discovered = len(found)
        first_run = not db.source_has_history(self.conn, row["id"])
        by_url = {normalize_url(d.url): d for d in found}
        new = [u for u in by_url if u not in db.seen(self.conn, row["id"], by_url)]

        limit = self.settings.first_run_limit if first_run else self.settings.max_new_per_run
        to_ingest, rest = new[:limit], new[limit:]
        if first_run:                                       # F-6: older posts are remembered, not ingested
            for u in rest:
                db.mark_seen(self.conn, row["id"], u, "skipped_first_run")
            report.skipped_first_run = len(rest)

        for u in to_ingest:
            try:
                status = self.ingest_one(source, by_url[u])
            except Exception as e:                           # not marked seen -> retried next run
                report.failed += 1
                log.warning("%s: %s failed: %s", row["slug"], u, e)
                continue
            if status == "duplicate":
                report.duplicates += 1
            else:
                report.added += 1
                report.statuses[status] = report.statuses.get(status, 0) + 1
            db.mark_seen(self.conn, row["id"], u, "duplicate" if status == "duplicate" else "ingested")

        report.ok = True
        db.mark_source_result(self.conn, row["id"], ok=True)
        return report

    # ---------- manual import (T3) ----------

    def import_url(self, url: str) -> tuple[str, str | None]:
        """Import one URL by hand. Lands in "later", not the inbox (PRD 6.4).
        Returns (status, item_id)."""
        sid = db.upsert_source(self.conn, slug="manual", name="Manual import", adapter="manual",
                               tier="manual", url=None, config={})
        source = {**dict(db.source_by_slug(self.conn, "manual")), "config": {}, "id": sid}
        status = self.ingest_one(source, Discovered(url=url), state="later")
        item = db.item_by_canonical(self.conn, normalize_url(url))
        if item is None:                                     # canonical differed from the URL given
            item = self.conn.execute("SELECT * FROM items WHERE url = ? ORDER BY created_at DESC LIMIT 1",
                                     (url,)).fetchone()
        return status, item["id"] if item else None

    # ---------- one article ----------

    def ingest_one(self, source: dict, d: Discovered, *, state: str = "inbox") -> str:
        """Returns the extraction status, or 'duplicate'."""
        cfg = source["config"]
        fetch_cfg = cfg.get("fetch", {})

        if db.item_by_canonical(self.conn, normalize_url(d.url)):
            return "duplicate"

        resp = self.fetcher.get(d.url)                       # follows redirects (e.g. DeepMind -> blog.google)
        page_html = resp.text
        meta = ex.page_meta(page_html)
        canonical = normalize_url(urljoin(resp.url, meta.canonical_url) if meta.canonical_url else resp.url)
        if db.item_by_canonical(self.conn, canonical):
            return "duplicate"

        content_page, content_url = page_html, resp.url
        follow = fetch_cfg.get("follow_link")                # e.g. Jepsen blog post -> full analysis
        if follow:
            target = _find_link(page_html, resp.url, follow)
            if target:
                content_page = self.fetcher.get(target).text
                content_url = target

        raw = content_page.encode("utf-8")
        raw_key = content_key("raw", raw, "html")
        self.blobs.put(raw_key, raw)

        summary = d.summary or meta.description
        result = ex.extract(content_page, content_url, summary=summary, selector=fetch_cfg.get("selector"))

        if result.ok:
            body, content_source, method = result.html, "extracted", result.method
        elif d.feed_html and word_count(BeautifulSoup(d.feed_html, "lxml").get_text(" ")) >= 150:
            body, content_source, method = d.feed_html, "feed", "feed"
        else:
            body, content_source, method = None, "summary_only", None

        content_html, content_text, blocks = normalize(body) if body else ("", "", [])
        item = {
            "source_id": source["id"],
            "url": d.url,
            "canonical_url": canonical,
            "external_id": _arxiv_id(canonical),
            "title": d.title or meta.title or canonical,
            "author": d.author or meta.author,
            "summary": summary,
            "published_at": d.published_at or _iso(meta.published_at),
            "discovered_at": db.now_iso(),
            "fetched_at": db.now_iso(),
            "content_html": content_html or None,
            "content_text": content_text or None,
            "raw_blob_key": raw_key,
            "content_source": content_source,
            "extraction_method": method,
            "extraction_status": result.status if content_source != "feed" else f"feed_fallback:{result.status}",
            "extractor_version": ex.EXTRACTOR_VERSION,
            "word_count": word_count(content_text),
            "lang": meta.lang,
            "meta": {"attempts": result.attempts, "content_url": content_url, "categories": d.categories},
            "state": state,
        }
        paragraphs = [{"pid": b.pid, "idx": b.idx, "kind": b.kind, "text": b.text} for b in blocks]
        db.insert_item(self.conn, item, paragraphs)
        return result.status if content_source == "extracted" else content_source


def _find_link(html: str, base: str, pattern: str) -> str | None:
    rx = re.compile(pattern)
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        url = urljoin(base, a["href"])
        if rx.search(url):
            return url
    return None


_ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})")


def _arxiv_id(url: str) -> str | None:
    m = _ARXIV.search(url)
    return f"arXiv:{m.group(1)}" if m else None


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
