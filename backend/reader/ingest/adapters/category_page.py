"""Sections with no feed (F-7): read a category listing page and pull out article links."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from reader.ingest.adapters import Discovered
from reader.ingest.fetch import Fetcher
from reader.ingest.urls import normalize_url


class CategoryPageAdapter:
    def discover(self, source: dict, fetcher: Fetcher) -> list[Discovered] | None:
        cfg = source["config"]
        resp = fetcher.get(source["url"])
        links = extract_links(resp.text, resp.url, cfg["link_pattern"], cfg.get("container_selector"))
        if not links:
            # A listing page with zero matching links almost always means a redesign or a
            # block page. Raise so the source is marked failed instead of silently "empty".
            raise ValueError("no article links matched; page redesigned or request blocked")
        return [Discovered(url=u, title=t) for u, t in links]


def extract_links(html: str, base_url: str, pattern: str,
                  container_selector: str | None = None) -> list[tuple[str, str | None]]:
    """(url, anchor text) for links matching `pattern`, in page order, without duplicates."""
    rx = re.compile(pattern)
    soup = BeautifulSoup(html, "lxml")
    scope = soup.select_one(container_selector) if container_selector else soup
    if scope is None:
        return []
    out: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for a in scope.find_all("a", href=True):
        url = normalize_url(urljoin(base_url, a["href"]))
        if not rx.match(url) or url in seen:
            continue
        seen.add(url)
        text = " ".join(a.get_text(" ", strip=True).split()) or None
        out.append((url, text))
    return out
