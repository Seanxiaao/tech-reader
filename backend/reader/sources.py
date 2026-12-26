"""Source configuration: config/sources.yaml is the source of truth; `sync` writes it to the DB.
`from_opml` turns an OPML export into a starting sources.yaml, `to_opml` goes the other way (S-2)."""
from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from reader import db

VALID_ADAPTERS = {"rss", "category_page"}
VALID_TIERS = {"blog", "paper", "manual"}


class ConfigError(ValueError):
    pass


def load(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text()) or {}
    sources = data.get("sources", [])
    seen: set[str] = set()
    for s in sources:
        for key in ("slug", "name", "adapter"):
            if not s.get(key):
                raise ConfigError(f"source is missing '{key}': {s}")
        if s["slug"] in seen:
            raise ConfigError(f"duplicate slug: {s['slug']}")
        seen.add(s["slug"])
        if s["adapter"] not in VALID_ADAPTERS:
            raise ConfigError(f"{s['slug']}: unknown adapter {s['adapter']!r}")
        s.setdefault("tier", "blog")
        if s["tier"] not in VALID_TIERS:
            raise ConfigError(f"{s['slug']}: unknown tier {s['tier']!r}")
        if s["adapter"] == "category_page" and not (s.get("config") or {}).get("link_pattern"):
            raise ConfigError(f"{s['slug']}: category_page needs config.link_pattern")
        if not s.get("url") and not (s.get("config") or {}).get("feed_urls"):
            raise ConfigError(f"{s['slug']}: needs url or config.feed_urls")
    return sources


def sync(conn: sqlite3.Connection, sources: list[dict], *, default_interval: int = 120) -> dict[str, int]:
    """Upsert every source from config; disable (not delete) sources no longer listed."""
    listed = set()
    with db.tx(conn):
        for s in sources:
            db.upsert_source(conn, slug=s["slug"], name=s["name"], adapter=s["adapter"], tier=s["tier"],
                             url=s.get("url"), config=s.get("config") or {},
                             enabled=s.get("enabled", True),
                             fetch_interval_min=s.get("fetch_interval_min", default_interval))
            listed.add(s["slug"])
        removed = [r["slug"] for r in db.list_sources(conn, enabled_only=False)
                   if r["slug"] not in listed and r["adapter"] != "manual"]
        for slug in removed:
            conn.execute("UPDATE sources SET enabled = 0, updated_at = ? WHERE slug = ?", (db.now_iso(), slug))
    return {"synced": len(listed), "disabled": len(removed)}


def from_opml(opml_text: str) -> dict:
    """OPML -> sources.yaml structure. Folder names become tags; everything starts as rss/blog."""
    root = ET.fromstring(opml_text)
    out = []
    used: set[str] = set()
    for folder in root.find("body") or []:
        tag = folder.get("text") or folder.get("title") or ""
        feeds = folder.findall("outline") if folder.get("type") != "rss" else [folder]
        for o in feeds:
            if o.get("type") != "rss" or not o.get("xmlUrl"):
                continue
            name = o.get("title") or o.get("text") or o.get("xmlUrl")
            slug = _slug(name, used)
            out.append({"slug": slug, "name": name, "adapter": "rss", "tier": "blog",
                        "url": o.get("xmlUrl"), "tags": [tag] if tag and folder is not o else []})
    return {"sources": out}


def to_opml(sources: list[dict]) -> tuple[str, list[str]]:
    """sources.yaml -> OPML for other readers. Returns (xml, names left out because they have no feed).
    Filters and fetch settings have no place in OPML, so other readers will show unfiltered feeds."""
    root = ET.Element("opml", version="2.0")
    ET.SubElement(ET.SubElement(root, "head"), "title").text = "Tech reader sources"
    body = ET.SubElement(root, "body")
    skipped = []
    for s in sources:
        if s["adapter"] != "rss":
            skipped.append(s["name"])
            continue
        feeds = (s.get("config") or {}).get("feed_urls") or [s["url"]]
        for i, feed in enumerate(feeds, 1):
            name = s["name"] if len(feeds) == 1 else f"{s['name']} ({i})"
            ET.SubElement(body, "outline", type="rss", text=name, title=name, xmlUrl=feed)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n", skipped


def _slug(name: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "source"
    slug, n = base, 2
    while slug in used:
        slug, n = f"{base}-{n}", n + 1
    used.add(slug)
    return slug
