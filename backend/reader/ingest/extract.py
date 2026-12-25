"""Full-text extraction with validation and fallbacks (F-3).

Order: trafilatura -> readability -> per-source CSS selector. Every candidate is checked
by `validate`; the first one that passes wins. If none passes, the caller falls back to
the feed's own full content, then to "summary only".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import trafilatura
from bs4 import BeautifulSoup
from readability import Document

from reader.ingest.normalize import word_count

EXTRACTOR_VERSION = "1"   # bump when extraction rules change; lets us find items to re-extract


@dataclass
class PageMeta:
    canonical_url: str | None = None
    title: str | None = None
    description: str | None = None
    published_at: str | None = None
    author: str | None = None
    lang: str | None = None


@dataclass
class Extraction:
    ok: bool
    method: str | None
    status: str
    html: str | None = None
    attempts: dict[str, str] = field(default_factory=dict)   # method -> validation status


def page_meta(html: str) -> PageMeta:
    soup = BeautifulSoup(html, "lxml")

    def meta(*names: str) -> str | None:
        for n in names:
            tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
            if tag and tag.get("content"):
                return tag["content"].strip()
        return None

    link = soup.find("link", rel=lambda v: v and "canonical" in (v if isinstance(v, list) else [v]))
    time_tag = soup.find("time", attrs={"datetime": True})
    html_tag = soup.find("html")
    lang = None
    if html_tag and html_tag.get("lang"):
        lang = html_tag["lang"].split("-")[0].lower() or None
    return PageMeta(
        canonical_url=link.get("href") if link else meta("og:url"),
        title=meta("og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else None),
        description=meta("og:description", "description", "twitter:description"),
        published_at=meta("article:published_time", "og:published_time", "date", "publish_date")
        or (time_tag["datetime"] if time_tag else None),
        author=meta("author", "article:author"),
        lang=lang,
    )


def extract(html: str, url: str, *, summary: str | None = None, selector: str | None = None) -> Extraction:
    attempts: dict[str, str] = {}
    for method, fn in (("trafilatura", _trafilatura),
                       ("readability", _readability),
                       ("selector", lambda h, u: _selector(h, selector) if selector else None)):
        candidate = fn(html, url)
        if not candidate:
            attempts[method] = "empty"
            continue
        status = validate(candidate, summary)
        attempts[method] = status
        if status == "ok":
            return Extraction(ok=True, method=method, status="ok", html=candidate, attempts=attempts)
    worst = next((s for s in attempts.values() if s != "empty"), "failed")
    return Extraction(ok=False, method=None, status=worst, attempts=attempts)


def validate(candidate_html: str, summary: str | None) -> str:
    """'ok' or the reason the candidate looks wrong."""
    soup = BeautifulSoup(candidate_html, "lxml")
    text = soup.get_text(" ", strip=True)
    words = word_count(text)
    if words < 150:
        return "too_short"                      # a teaser or just navigation
    summary_text = _plain(summary) if summary else ""
    if summary_text and words < 2 * word_count(summary_text):
        return "shorter_than_expected"          # barely longer than the feed's summary
    if summary_text and not _contains_first_sentence(text, summary_text):
        return "summary_not_found"              # probably extracted the wrong part of the page
    link_words = sum(word_count(a.get_text(" ", strip=True)) for a in soup.find_all("a"))
    if words and link_words / words > 0.4:
        return "too_many_links"                 # looks like a list page or navigation
    return "ok"


# ---------- extractors ----------

def _trafilatura(html: str, url: str) -> str | None:
    return trafilatura.extract(html, url=url, output_format="html", include_formatting=True,
                               include_links=True, include_images=True, include_tables=True,
                               favor_recall=True)


def _readability(html: str, url: str) -> str | None:
    try:
        return Document(html, url=url).summary(html_partial=True)
    except Exception:
        return None


def _selector(html: str, selector: str) -> str | None:
    node = BeautifulSoup(html, "lxml").select_one(selector)
    return str(node) if node else None


# ---------- helpers ----------

def _plain(html_or_text: str) -> str:
    return " ".join(BeautifulSoup(html_or_text, "lxml").get_text(" ", strip=True).split())


def _contains_first_sentence(text: str, summary: str) -> bool:
    """Fuzzy check that the summary's opening is somewhere in the article text.

    Feeds often rephrase or truncate the summary, so we accept a close match of the first
    ~12 words rather than requiring an exact substring.
    """
    first = re.split(r"(?<=[.!?])\s", summary.strip(), maxsplit=1)[0]
    probe = " ".join(first.split()[:12]).lower()
    if len(probe.split()) < 5:
        return True                             # too short to be a meaningful check
    hay = " ".join(text.split()).lower()
    if probe in hay:
        return True
    window = len(probe)
    best = 0.0
    step = max(1, window // 4)
    for i in range(0, max(1, len(hay) - window), step):
        best = max(best, SequenceMatcher(None, probe, hay[i:i + window]).ratio())
        if best > 0.8:
            return True
    return False
