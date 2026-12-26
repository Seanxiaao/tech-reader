"""Download the images of stored articles.

Runs after the articles are saved, so an image can never make an article fail. One that
cannot be downloaded is marked failed and the reader shows it from its original address.
"""
from __future__ import annotations

import logging
import sqlite3
from collections import OrderedDict, deque
from urllib.parse import urlsplit

from reader import db
from reader.blobstore import BlobStore, content_key
from reader.ingest.fetch import ACCEPT_IMAGE, Fetcher, Refused, Response

log = logging.getLogger("reader.images")

MAX_BYTES = 20 * 1024 * 1024
MAX_ATTEMPTS = 3             # runs, each with the fetcher's own retries
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
        "image/avif": "avif", "image/svg+xml": "svg"}


def download_images(conn: sqlite3.Connection, fetcher: Fetcher, blobs: BlobStore) -> dict[str, int]:
    """Returns {status: count} for the images tried."""
    counts: dict[str, int] = {}
    for row in _alternate_hosts(db.pending_images(conn)):
        try:
            resp = fetcher.get(row["url"], accept=ACCEPT_IMAGE)
            mime = _image_type(resp)
            key = content_key("img", resp.content, _EXT[mime])
            if not blobs.exists(key):
                blobs.put(key, resp.content)
        except Exception as e:                               # one bad image never stops the rest
            status = "failed" if row["attempts"] + 1 >= MAX_ATTEMPTS or isinstance(e, Refused) else "pending"
            db.mark_image(conn, row["id"], status=status, error=str(e))
            log.info("image %s: %s", row["url"], e)
        else:
            status = "ok"
            db.mark_image(conn, row["id"], status=status, blob_key=key, content_type=mime, size=len(resp.content))
        counts[status] = counts.get(status, 0) + 1
    return counts


def _image_type(resp: Response) -> str:
    """Judge by the bytes: servers mislabel images, and an error page can arrive as a 200."""
    data = resp.content
    if len(data) > MAX_BYTES:
        raise Refused(f"too large: {len(data)} bytes")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    head = data[:1000].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in data[:5000].lower():
        return "image/svg+xml"
    raise Refused(f"not an image: {resp.headers.get('content-type', 'no content type')}")


def _alternate_hosts(rows: list[sqlite3.Row]):
    """Take one image per host in turn, so the 2 s gap per host is spent on the other hosts."""
    queues: OrderedDict[str, deque] = OrderedDict()
    for r in rows:
        queues.setdefault(urlsplit(r["url"]).netloc, deque()).append(r)
    while queues:
        for host in list(queues):
            yield queues[host].popleft()
            if not queues[host]:
                del queues[host]
