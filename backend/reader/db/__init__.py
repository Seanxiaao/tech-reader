"""SQLite access: connection, schema bootstrap, and the queries the rest of the app uses."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any, Iterable

from reader.ingest.normalize import word_count


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_connection(path)
    init_schema(conn)
    return conn


def open_connection(path: Path) -> sqlite3.Connection:
    """Connect to a database whose schema exists. The API opens one of these per request."""
    # autocommit; use `with tx(conn)` for transactions. The worker and the API write to the same
    # file, so wait for each other's locks. FastAPI may use a request's connection from two threads,
    # one after the other.
    conn = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(resources.files("reader.db").joinpath("schema.sql").read_text())


class tx:
    """`with tx(conn):` runs the block in one transaction (rolled back on error)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, *_: Any) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")


# ---------- sources ----------

def upsert_source(conn: sqlite3.Connection, *, slug: str, name: str, adapter: str, tier: str,
                  url: str | None, config: dict, enabled: bool = True,
                  fetch_interval_min: int = 120) -> str:
    row = conn.execute("SELECT id FROM sources WHERE slug = ?", (slug,)).fetchone()
    ts = now_iso()
    cfg = json.dumps(config, sort_keys=True)
    if row:
        conn.execute(
            """UPDATE sources SET name=?, adapter=?, tier=?, url=?, config_json=?, enabled=?,
                   fetch_interval_min=?, updated_at=?, deleted_at=NULL WHERE id=?""",
            (name, adapter, tier, url, cfg, int(enabled), fetch_interval_min, ts, row["id"]))
        return row["id"]
    sid = new_id()
    conn.execute(
        """INSERT INTO sources (id, slug, name, adapter, tier, url, config_json, enabled,
               fetch_interval_min, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, slug, name, adapter, tier, url, cfg, int(enabled), fetch_interval_min, ts, ts))
    return sid


def list_sources(conn: sqlite3.Connection, *, enabled_only: bool = True) -> list[sqlite3.Row]:
    q = "SELECT * FROM sources WHERE deleted_at IS NULL"
    if enabled_only:
        q += " AND enabled = 1"
    return conn.execute(q + " ORDER BY slug").fetchall()


def source_by_slug(conn: sqlite3.Connection, slug: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM sources WHERE slug = ? AND deleted_at IS NULL", (slug,)).fetchone()


def mark_source_result(conn: sqlite3.Connection, source_id: str, *, ok: bool, error: str | None = None) -> None:
    ts = now_iso()
    if ok:
        conn.execute("""UPDATE sources SET last_fetched_at=?, last_ok_at=?, fail_count=0,
                        last_error=NULL, updated_at=? WHERE id=?""", (ts, ts, ts, source_id))
    else:
        conn.execute("""UPDATE sources SET last_fetched_at=?, fail_count=fail_count+1,
                        last_error=?, updated_at=? WHERE id=?""", (ts, (error or "")[:500], ts, source_id))


def source_has_history(conn: sqlite3.Connection, source_id: str) -> bool:
    return conn.execute("SELECT 1 FROM seen_urls WHERE source_id = ? LIMIT 1", (source_id,)).fetchone() is not None


# ---------- seen urls ----------

def seen(conn: sqlite3.Connection, source_id: str, urls: Iterable[str]) -> set[str]:
    urls = list(urls)
    if not urls:
        return set()
    marks = ",".join("?" * len(urls))
    rows = conn.execute(f"SELECT url FROM seen_urls WHERE source_id = ? AND url IN ({marks})",
                        (source_id, *urls)).fetchall()
    return {r["url"] for r in rows}


def mark_seen(conn: sqlite3.Connection, source_id: str, url: str, status: str) -> None:
    conn.execute("""INSERT INTO seen_urls (source_id, url, status, first_seen) VALUES (?,?,?,?)
                    ON CONFLICT(source_id, url) DO UPDATE SET status=excluded.status""",
                 (source_id, url, status, now_iso()))


# ---------- items ----------

def item_by_canonical(conn: sqlite3.Connection, canonical_url: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM items WHERE canonical_url = ?", (canonical_url,)).fetchone()


def same_title(conn: sqlite3.Connection, title: str, source_id: str, published_at: str | None,
               days: int = 7) -> sqlite3.Row | None:
    """An item from another source with the same title, published within `days` (F-2).

    Exact, not similar: similar titles are parts 1 and 2 of a post, or two releases. Titles of
    one or two words ("Introduction") say too little.
    """
    key = _title_key(title)
    if not published_at or word_count(key) < 3:
        return None
    rows = conn.execute("""SELECT * FROM items WHERE source_id != ? AND deleted_at IS NULL
                           AND ABS(julianday(published_at) - julianday(?)) <= ?""", (source_id, published_at, days))
    return next((r for r in rows if _title_key(r["title"]) == key), None)


def _title_key(title: str) -> str:
    return " ".join(re.findall(r"\w+", title.casefold()))


def insert_item(conn: sqlite3.Connection, item: dict, paragraphs: list[dict]) -> str:
    """Insert an item, its paragraphs and its search row in one transaction."""
    iid = new_id()
    ts = now_iso()
    row = {"id": iid, "created_at": ts, "updated_at": ts, **item}
    row["meta_json"] = json.dumps(row.pop("meta", {}) or {}, sort_keys=True)
    cols = ",".join(row)
    with tx(conn):
        conn.execute(f"INSERT INTO items ({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        _insert_text(conn, iid, paragraphs)
    return iid


def update_item_content(conn: sqlite3.Connection, item_id: str, fields: dict, paragraphs: list[dict]) -> None:
    """Replace an item's extracted content, paragraphs and search row in one transaction."""
    row = {**fields, "updated_at": now_iso()}
    row["meta_json"] = json.dumps(row.pop("meta", {}) or {}, sort_keys=True)
    with tx(conn):
        conn.execute(f"UPDATE items SET {','.join(f'{c}=?' for c in row)} WHERE id = ?", (*row.values(), item_id))
        conn.execute("DELETE FROM paragraphs WHERE item_id = ?", (item_id,))
        conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))
        _insert_text(conn, item_id, paragraphs)


def _insert_text(conn: sqlite3.Connection, item_id: str, paragraphs: list[dict]) -> None:
    conn.executemany(
        "INSERT INTO paragraphs (item_id, pid, idx, kind, text) VALUES (?,?,?,?,?)",
        [(item_id, p["pid"], p["idx"], p["kind"], p["text"]) for p in paragraphs])
    conn.execute("""INSERT INTO items_fts (item_id, title, content_text)
                    SELECT id, title, COALESCE(content_text, summary, '') FROM items WHERE id = ?""", (item_id,))


def items_with_raw(conn: sqlite3.Connection, slugs: list[str] | None = None) -> list[sqlite3.Row]:
    """Items whose original HTML is archived, with their source's slug, adapter and config."""
    q = """SELECT i.*, s.slug, s.adapter, s.config_json FROM items i JOIN sources s ON s.id = i.source_id
           WHERE i.deleted_at IS NULL AND i.raw_blob_key IS NOT NULL"""
    if slugs:
        q += f" AND s.slug IN ({','.join('?' * len(slugs))})"
    return conn.execute(q + " ORDER BY s.slug, i.published_at DESC", tuple(slugs or ())).fetchall()


def has_highlights(conn: sqlite3.Connection, item_id: str) -> bool:
    """Highlights or conversations: both point at paragraph ids."""
    return conn.execute("""SELECT 1 FROM highlights WHERE item_id = :id AND deleted_at IS NULL
                           UNION ALL SELECT 1 FROM chats WHERE item_id = :id AND deleted_at IS NULL LIMIT 1""",
                        {"id": item_id}).fetchone() is not None


# ---------- images ----------

def add_images(conn: sqlite3.Connection, urls: Iterable[str]) -> None:
    """Queue images for download; ones already known are left as they are."""
    ts = now_iso()
    conn.executemany("INSERT OR IGNORE INTO images (id, url, created_at, updated_at) VALUES (?,?,?,?)",
                     [(new_id(), u, ts, ts) for u in urls])


def pending_images(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("""SELECT * FROM images WHERE status = 'pending' AND deleted_at IS NULL
                           ORDER BY created_at, rowid""").fetchall()


def mark_image(conn: sqlite3.Connection, image_id: str, *, status: str, blob_key: str | None = None,
               content_type: str | None = None, size: int | None = None, error: str | None = None) -> None:
    conn.execute("""UPDATE images SET status=?, blob_key=?, content_type=?, bytes=?, error=?,
                    attempts=attempts+1, updated_at=? WHERE id=?""",
                 (status, blob_key, content_type, size, (error or "")[:500] or None, now_iso(), image_id))


# ---------- http cache ----------

def get_http_cache(conn: sqlite3.Connection, url: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM http_cache WHERE url = ?", (url,)).fetchone()


def put_http_cache(conn: sqlite3.Connection, url: str, etag: str | None, last_modified: str | None) -> None:
    conn.execute("""INSERT INTO http_cache (url, etag, last_modified, fetched_at) VALUES (?,?,?,?)
                    ON CONFLICT(url) DO UPDATE SET etag=excluded.etag,
                    last_modified=excluded.last_modified, fetched_at=excluded.fetched_at""",
                 (url, etag, last_modified, now_iso()))
