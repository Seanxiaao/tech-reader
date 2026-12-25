"""URL normalization shared by discovery and dedupe (F-2)."""
from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Tracking parameters that never change which article a URL points to.
_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
             "utm_id", "ref", "ref_src", "source", "gclid", "fbclid", "mc_cid", "mc_eid"}


def normalize_url(url: str) -> str:
    """Lowercase scheme/host, drop fragment, tracking params and trailing slash; keep meaningful query."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    if scheme == "http":
        scheme = "https"
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/") or "/"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if k.lower() not in _TRACKING])
    return urlunsplit((scheme, host, path, query, ""))
