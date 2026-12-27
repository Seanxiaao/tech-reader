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
from reader.ingest.fetch import Fetcher, Refused
from reader.ingest.images import download_images
from reader.ingest.normalize import Block, image_urls, normalize, word_count
from reader.ingest.placeholders import Placeholders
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


@dataclass
class Content:
    """What to store for one article: columns of `items`, its blocks, and extraction details."""
    fields: dict
    blocks: list[Block]
    result: ex.Extraction


# Better content never gets replaced by worse on re-extraction.
_RANK = {"summary_only": 0, "feed": 1, "extracted": 2}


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
        reports = [self.run_source(r) for r in rows if r["adapter"] != "manual"]
        self.download_images()
        return reports

    def download_images(self) -> dict[str, int]:
        return download_images(self.conn, self.fetcher, self.blobs)

    # ---------- one source ----------

    def run_source(self, row: sqlite3.Row) -> SourceReport:
        source = {**dict(row), "config": json.loads(row["config_json"])}
        report = SourceReport(slug=row["slug"], ok=False)
        self.fetcher.discard_validators()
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
                status, _ = self.ingest_one(source, by_url[u])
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

        # Accept a 304 next time only if nothing from this feed is still waiting.
        if report.failed == 0 and (first_run or not rest):
            self.fetcher.commit_validators()

        report.ok = True
        db.mark_source_result(self.conn, row["id"], ok=True)
        return report

    # ---------- manual import (T3) ----------

    def import_url(self, url: str) -> tuple[str, str]:
        """Import one URL by hand. Lands in "later", not the inbox (PRD 6.4).
        Returns (status, item_id); status is 'duplicate' if the article was already here."""
        arxiv = arxiv_id(url)
        sid = db.upsert_source(self.conn, slug="manual", name="Manual import", adapter="manual",
                               tier="manual", url=None, config={})
        source = {**dict(db.source_by_slug(self.conn, "manual")), "config": {}, "id": sid}
        if arxiv:
            return self._ingest_arxiv(source, arxiv)
        return self.ingest_one(source, Discovered(url=url), state="later")

    def _ingest_arxiv(self, source: dict, arxiv: str) -> tuple[str, str]:
        """Details from the abstract page, text from arXiv's HTML version. Papers without one keep
        the abstract as a summary (no PDF support for now)."""
        abs_url = f"https://arxiv.org/abs/{arxiv}"
        known = db.item_by_canonical(self.conn, normalize_url(abs_url))
        if known:
            return "duplicate", known["id"]
        about = ex.arxiv_meta(self.fetcher.get(abs_url).text)
        url, page, raw_key = f"https://arxiv.org/html/{arxiv}", None, None
        try:
            resp = self.fetcher.get(url)
            url, page = resp.url, resp.text
        except Refused:                                      # 404: no HTML version
            log.info("arXiv %s has no HTML version", arxiv)
        if page:
            raw = page.encode("utf-8")
            raw_key = content_key("raw", raw, "html")
            self.blobs.put(raw_key, raw)
        content = self._content(page or "<html></html>", url, summary=about.description, description=None,
                                feed_html=None, selector=None, abstract=True)
        now = db.now_iso()
        item_id = db.insert_item(self.conn, {
            "source_id": source["id"], "url": abs_url, "canonical_url": normalize_url(abs_url),
            "external_id": f"arXiv:{arxiv}", "title": about.title or f"arXiv:{arxiv}", "author": about.author,
            "published_at": _iso(about.published_at), "discovered_at": now, "fetched_at": now,
            "raw_blob_key": raw_key, **content.fields, "lang": "en", "state": "later",
            "meta": {"attempts": content.result.attempts, "warning": content.result.warning, "content_url": url},
        }, _paragraphs(content.blocks))
        db.add_images(self.conn, image_urls(content.fields["content_html"]))
        return content.fields["content_source"], item_id

    # ---------- one article ----------

    def ingest_one(self, source: dict, d: Discovered, *, state: str = "inbox") -> tuple[str, str]:
        """Returns (extraction status or 'duplicate', item id)."""
        cfg = source["config"]
        fetch_cfg = cfg.get("fetch", {})

        known = db.item_by_canonical(self.conn, normalize_url(d.url))
        if known:
            return "duplicate", known["id"]

        try:
            resp = self.fetcher.get(d.url)                   # follows redirects (e.g. DeepMind -> blog.google)
        except Refused:                                      # Netflix (Medium) turns servers away: HTTP 403
            if not ex.is_full_text(d.feed_html):
                raise
            return self._ingest_from_feed(source, d, state)
        page_html = resp.text
        meta = ex.page_meta(page_html)
        canonical = normalize_url(urljoin(resp.url, meta.canonical_url) if meta.canonical_url else resp.url)
        known = db.item_by_canonical(self.conn, canonical)
        if known:
            return "duplicate", known["id"]

        # Link text on a listing page comes with labels and dates; the article's own title is clean.
        title = meta.title or d.title if source["adapter"] == "category_page" else d.title or meta.title
        published_at = d.published_at or _iso(meta.published_at)
        if source["adapter"] != "manual":                    # an import is a deliberate choice
            known = db.same_title(self.conn, title or "", source["id"], published_at)
            if known:
                log.info("%s: same title as %s", d.url, known["url"])
                return "duplicate", known["id"]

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

        content = self._content(content_page, content_url, summary=d.summary, description=meta.description,
                                feed_html=d.feed_html, selector=fetch_cfg.get("selector"))
        result = content.result
        item = {
            "source_id": source["id"],
            "url": d.url,
            "canonical_url": canonical,
            "external_id": f"arXiv:{arxiv_id(canonical)}" if arxiv_id(canonical) else None,
            "title": title or canonical,
            "author": d.author or meta.author,
            "published_at": published_at,
            "discovered_at": db.now_iso(),
            "fetched_at": db.now_iso(),
            "raw_blob_key": raw_key,
            **content.fields,
            "lang": meta.lang,
            "meta": {"attempts": result.attempts, "warning": result.warning,
                     "content_url": content_url, "categories": d.categories},
            "state": state,
        }
        item_id = db.insert_item(self.conn, item, _paragraphs(content.blocks))
        db.add_images(self.conn, image_urls(content.fields["content_html"]))
        source_kind = content.fields["content_source"]
        return (result.status if source_kind == "extracted" else source_kind), item_id

    def _ingest_from_feed(self, source: dict, d: Discovered, state: str) -> tuple[str, str]:
        """The site refuses the page, but published the whole article in its feed. There is no page
        to archive, so `reextract` leaves these alone."""
        known = db.same_title(self.conn, d.title or "", source["id"], d.published_at)
        if known:
            return "duplicate", known["id"]
        content = self._content("<html></html>", d.url, summary=d.summary, description=None,
                                feed_html=d.feed_html, selector=None)
        now, url = db.now_iso(), normalize_url(d.url)
        item_id = db.insert_item(self.conn, {
            "source_id": source["id"], "url": d.url, "canonical_url": url, "title": d.title or url,
            "author": d.author, "published_at": d.published_at, "discovered_at": now, "fetched_at": now,
            "raw_blob_key": None, **content.fields, "state": state,
            "lang": "en",                                    # every feed we follow is in English (sources.yaml)
            "meta": {"attempts": content.result.attempts, "warning": "page_refused", "content_url": d.url,
                     "categories": d.categories},
        }, _paragraphs(content.blocks))
        db.add_images(self.conn, image_urls(content.fields["content_html"]))
        return content.fields["content_source"], item_id

    def _content(self, page: str, url: str, *, summary: str | None, description: str | None,
                 feed_html: str | None, selector: str | None, abstract: bool = False) -> Content:
        """Extract, validate, fall back, normalize. Shared by ingestion and re-extraction."""
        if not abstract and ex.is_full_text(summary):                         # the "summary" is the whole post
            feed_html, summary = feed_html or summary, None
        summary = summary or description
        result = ex.extract(page, url, summary=summary, selector=selector)

        if result.ok:
            body, content_source, method = result.html, "extracted", result.method
        elif ex.is_full_text(feed_html):
            marks = Placeholders(url)
            body, content_source, method = marks.restore(marks.hide(feed_html)), "feed", "feed"
        else:
            body, content_source, method = None, "summary_only", None

        content_html, content_text, blocks = normalize(body, url) if body else ("", "", [])
        return Content(blocks=blocks, result=result, fields={
            "summary": summary,
            "content_html": content_html or None,
            "content_text": content_text or None,
            "content_source": content_source,
            "extraction_method": method,
            "extraction_status": result.status if content_source != "feed" else f"feed_fallback:{result.status}",
            "extractor_version": ex.EXTRACTOR_VERSION,
            "word_count": word_count(content_text),
        })

    # ---------- re-extraction from archived HTML ----------

    def reextract(self, slugs: list[str] | None = None) -> dict[str, dict[str, int]]:
        """Run the current extractor over stored raw HTML, without touching the network.

        Returns {source slug: {outcome: count}}. An item keeps what it has if the new result
        is worse, or if it has highlights (they point at its current paragraph ids).
        """
        out: dict[str, dict[str, int]] = {}
        for row in db.items_with_raw(self.conn, slugs):
            outcome = self._reextract_one(row)
            counts = out.setdefault(row["slug"], {})
            counts[outcome] = counts.get(outcome, 0) + 1
        return out

    def _reextract_one(self, row: sqlite3.Row) -> str:
        if db.has_highlights(self.conn, row["id"]):
            return "kept_has_highlights"
        fetch_cfg = json.loads(row["config_json"]).get("fetch", {})
        info = json.loads(row["meta_json"])
        page = self.blobs.get(row["raw_blob_key"]).decode("utf-8")
        page_meta = ex.page_meta(page)
        content = self._content(page, info.get("content_url") or row["url"], summary=row["summary"],
                                description=page_meta.description, feed_html=None,
                                selector=fetch_cfg.get("selector"),
                                abstract=(row["external_id"] or "").startswith("arXiv:"))
        new_source = content.fields["content_source"]
        if _RANK[new_source] < _RANK[row["content_source"]]:
            return "kept_better_content"

        fields = dict(content.fields)
        if not fetch_cfg.get("follow_link"):                 # else the archived page is not the post itself
            fields["published_at"] = row["published_at"] or _iso(page_meta.published_at)
            if row["adapter"] == "category_page" and page_meta.title:
                fields["title"] = page_meta.title
        info.update(attempts=content.result.attempts, warning=content.result.warning)
        db.update_item_content(self.conn, row["id"], {**fields, "meta": info}, _paragraphs(content.blocks))
        db.add_images(self.conn, image_urls(fields["content_html"]))
        return new_source


def _paragraphs(blocks: list[Block]) -> list[dict]:
    return [{"pid": b.pid, "idx": b.idx, "kind": b.kind, "text": b.text} for b in blocks]


def _find_link(html: str, base: str, pattern: str) -> str | None:
    rx = re.compile(pattern)
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        url = urljoin(base, a["href"])
        if rx.search(url):
            return url
    return None


_ARXIV = re.compile(r"^(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)?"
                    r"(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?/?(?:[?#].*)?$", re.I)


def arxiv_id(text: str) -> str | None:
    """The id in "2305.20050", "arXiv:2305.20050v1" or an arxiv.org address; versions are dropped."""
    m = _ARXIV.match(text.strip())
    return m.group(1) if m else None


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
