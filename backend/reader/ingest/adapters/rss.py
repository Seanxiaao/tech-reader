"""RSS / Atom feeds, with optional category and URL filters (S-3)."""
from __future__ import annotations

import calendar
import re
from datetime import datetime, timezone

import feedparser

from reader.ingest.adapters import Discovered
from reader.ingest.fetch import Fetcher


class RSSAdapter:
    def discover(self, source: dict, fetcher: Fetcher) -> list[Discovered] | None:
        cfg = source["config"]
        urls = cfg.get("feed_urls") or [source["url"]]
        out: list[Discovered] = []
        any_modified = False
        for feed_url in urls:
            resp = fetcher.get(feed_url, conditional=True)
            if resp.not_modified:
                continue
            any_modified = True
            out.extend(parse_feed(resp.content))
        if not any_modified:
            return None
        return apply_filters(_dedupe(sorted(out, key=lambda d: d.published_at or "", reverse=True)), cfg)


def parse_feed(content: bytes) -> list[Discovered]:
    parsed = feedparser.parse(content)
    out: list[Discovered] = []
    for e in parsed.entries:
        link = e.get("link")
        if not link:
            continue
        full = None
        if e.get("content"):
            full = max((c.get("value", "") for c in e["content"]), key=len) or None
        out.append(Discovered(
            url=link,
            title=(e.get("title") or "").strip() or None,
            published_at=_date(e.get("published_parsed") or e.get("updated_parsed")),
            summary=(e.get("summary") or "").strip() or None,
            author=e.get("author"),
            categories=[t.get("term", "").strip() for t in e.get("tags", []) if t.get("term")],
            feed_html=full,
        ))
    return out


def apply_filters(items: list[Discovered], cfg: dict) -> list[Discovered]:
    f = cfg.get("filter") or {}
    keep = items
    if f.get("category_in"):
        wanted = {c.lower() for c in f["category_in"]}
        keep = [d for d in keep if wanted & {c.lower() for c in d.categories}]
    if f.get("url_regex"):
        rx = re.compile(f["url_regex"])
        keep = [d for d in keep if rx.search(d.url)]
    if f.get("title_exclude_regex"):
        rx = re.compile(f["title_exclude_regex"], re.I)
        keep = [d for d in keep if not rx.search(d.title or "")]
    return keep


def _dedupe(items: list[Discovered]) -> list[Discovered]:
    seen: set[str] = set()
    out = []
    for d in items:
        if d.url not in seen:
            seen.add(d.url)
            out.append(d)
    return out


def _date(struct) -> str | None:
    if not struct:
        return None
    return datetime.fromtimestamp(calendar.timegm(struct), tz=timezone.utc).isoformat()
