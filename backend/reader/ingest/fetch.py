"""Polite HTTP fetching (F-8): per-host rate limit, robots.txt, conditional GET, retries."""
from __future__ import annotations

import sqlite3
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import urlsplit

import requests

from reader import db
from reader.config import Settings


MAX_CRAWL_DELAY = 30.0
ACCEPT_PAGE = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ACCEPT_IMAGE = "image/avif,image/webp,image/*,*/*;q=0.5"


@dataclass
class Response:
    url: str              # final URL after redirects
    status: int
    content: bytes
    headers: dict[str, str]

    @property
    def text(self) -> str:
        return self.content.decode(self._charset(), errors="replace")

    @property
    def not_modified(self) -> bool:
        return self.status == 304

    def _charset(self) -> str:
        ctype = self.headers.get("content-type", "")
        for part in ctype.split(";"):
            part = part.strip()
            if part.lower().startswith("charset="):
                return part.split("=", 1)[1].strip('"') or "utf-8"
        return "utf-8"


class Transport(Protocol):
    """The only thing that touches the network; tests swap in a fake."""
    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> Response: ...


def requests_transport(session: requests.Session | None = None) -> Transport:
    s = session or requests.Session()

    def call(url: str, headers: dict[str, str], timeout: float) -> Response:
        r = s.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        return Response(url=r.url, status=r.status_code, content=r.content,
                        headers={k.lower(): v for k, v in r.headers.items()})
    return call


class FetchError(Exception):
    pass


class Refused(FetchError):
    """Trying again later won't help: robots.txt, 403, 404, or unusable content."""


class Fetcher:
    def __init__(self, settings: Settings, conn: sqlite3.Connection, transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self.settings = settings
        self.conn = conn
        self.transport = transport or requests_transport()
        self.sleep = sleep
        self.clock = clock
        self._validators: dict[str, tuple[str | None, str | None]] = {}   # url -> (etag, last-modified)
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}

    def get(self, url: str, *, conditional: bool = False, accept: str = ACCEPT_PAGE) -> Response:
        """GET with politeness. With conditional=True, sends ETag/If-Modified-Since and may return 304.

        New validators are held until `commit_validators`: saving them before the feed's articles
        are stored would turn a failed article into a 304 next time, so it would never be retried.
        """
        if not self._allowed(url):
            raise Refused(f"robots.txt disallows {url}")
        headers = {"User-Agent": self.settings.user_agent, "Accept": accept}
        if conditional:
            cached = db.get_http_cache(self.conn, url)
            if cached and cached["etag"]:
                headers["If-None-Match"] = cached["etag"]
            if cached and cached["last_modified"]:
                headers["If-Modified-Since"] = cached["last_modified"]

        resp = self._with_retries(url, headers)
        if conditional and resp.status == 200:
            self._validators[url] = (resp.headers.get("etag"), resp.headers.get("last-modified"))
        return resp

    def commit_validators(self) -> None:
        for url, (etag, last_modified) in self._validators.items():
            db.put_http_cache(self.conn, url, etag, last_modified)
        self._validators.clear()

    def discard_validators(self) -> None:
        self._validators.clear()

    # ---------- internals ----------

    def _with_retries(self, url: str, headers: dict[str, str]) -> Response:
        last_error: Exception | None = None
        for attempt in range(self.settings.max_retries):
            self._wait_turn(url)
            try:
                resp = self.transport(url, headers, self.settings.request_timeout_seconds)
            except requests.RequestException as e:
                last_error = e
            else:
                if resp.status in (200, 304):
                    return resp
                if resp.status in (403, 404, 410, 451):          # retrying won't help
                    raise Refused(f"HTTP {resp.status} for {url}")
                last_error = FetchError(f"HTTP {resp.status} for {url}")
            if attempt < self.settings.max_retries - 1:
                self.sleep(2 ** (attempt + 1))                   # 2 s, 4 s
        raise FetchError(str(last_error))

    def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc
        if host in self._last:
            wait = self._gap(host) - (self.clock() - self._last[host])
            if wait > 0:
                self.sleep(wait)
        self._last[host] = self.clock()

    def _gap(self, host: str) -> float:
        """At least the configured gap; longer if robots.txt asks for it (arXiv: 15 s)."""
        rp = self._robots.get(host)
        asked = rp.crawl_delay(self.settings.user_agent) if rp else None
        return max(self.settings.request_gap_seconds, min(float(asked or 0), MAX_CRAWL_DELAY))

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.netloc
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"{parts.scheme}://{host}/robots.txt"
            try:
                self._wait_turn(robots_url)
                r = self.transport(robots_url, {"User-Agent": self.settings.user_agent},
                                   self.settings.request_timeout_seconds)
                rp.parse(r.text.splitlines() if r.status == 200 else [])
            except Exception:
                rp.parse([])                                      # unreachable robots.txt: allow
            self._robots[host] = rp
        return self._robots[host].can_fetch(self.settings.user_agent, url)
