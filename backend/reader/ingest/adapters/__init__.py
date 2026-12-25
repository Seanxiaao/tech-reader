"""Source adapters: each one only *discovers* articles (URL + metadata). Getting the
full text is the pipeline's job, the same for every source (F-3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from reader.ingest.fetch import Fetcher


@dataclass
class Discovered:
    url: str
    title: str | None = None
    published_at: str | None = None     # ISO 8601, UTC
    summary: str | None = None
    author: str | None = None
    categories: list[str] = field(default_factory=list)
    feed_html: str | None = None        # full content the feed itself carried, if any (fallback only)


class Adapter(Protocol):
    def discover(self, source: dict, fetcher: Fetcher) -> list[Discovered] | None:
        """Newest first. None means "not modified since last time" (HTTP 304)."""
        ...


def get_adapter(name: str) -> Adapter:
    from reader.ingest.adapters.category_page import CategoryPageAdapter
    from reader.ingest.adapters.rss import RSSAdapter

    adapters: dict[str, Adapter] = {"rss": RSSAdapter(), "category_page": CategoryPageAdapter()}
    if name not in adapters:
        raise ValueError(f"unknown adapter: {name}")
    return adapters[name]
