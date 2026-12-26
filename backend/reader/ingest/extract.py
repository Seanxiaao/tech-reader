"""Full-text extraction with validation and fallbacks (F-3).

Order: trafilatura -> readability -> per-source CSS selector. Every candidate is checked
by `validate`; the first one that passes wins, unless a later one that also passes is much
longer (the first was cut off). If none passes, the caller falls back to the feed's own
full content, then to "summary only".

A summary that does not appear in the text is only a warning: most sites write a separate
blurb for the feed, so its absence says little about the extraction.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher

import trafilatura
from bs4 import BeautifulSoup
from readability import Document

from reader.ingest.normalize import word_count
from reader.ingest.placeholders import Placeholders

EXTRACTOR_VERSION = "3"   # bump when extraction rules change; lets us find items to re-extract
FULL_TEXT_WORDS = 150      # at least this many words is an article body, fewer is a teaser
MUCH_LONGER = 1.5          # a later candidate this many times longer replaces an earlier one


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
    warning: str | None = None                               # suspicious, but not a reason to reject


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
        or _json_ld_date(soup) or (time_tag["datetime"] if time_tag else None) or _date_near_title(soup),
        author=meta("author", "article:author"),
        lang=lang,
    )


def arxiv_meta(html: str) -> PageMeta:
    """Citation tags of an arxiv.org/abs page."""
    soup = BeautifulSoup(html, "lxml")

    def all_of(name: str) -> list[str]:
        return [t["content"].strip() for t in soup.find_all("meta", attrs={"name": name}) if t.get("content")]

    authors = [" ".join(reversed(a.split(", ", 1))) for a in all_of("citation_author")]   # "Vaswani, Ashish"
    return PageMeta(title=next(iter(all_of("citation_title")), None),
                    description=next(iter(all_of("citation_abstract")), None),
                    published_at=next((d.replace("/", "-") for d in all_of("citation_date")), None),
                    author=", ".join(authors) or None)


def extract(html: str, url: str, *, summary: str | None = None, selector: str | None = None) -> Extraction:
    attempts: dict[str, str] = {}
    marks = Placeholders(url)
    html = marks.hide(html)
    best: tuple[int, str, str] | None = None                 # (words, method, html)
    for method, fn in (("trafilatura", _trafilatura),
                       ("readability", _readability),
                       ("selector", lambda h, u: _selector(h, selector) if selector else None)):
        candidate = fn(html, url)
        if not candidate:
            attempts[method] = "empty"
            continue
        candidate = marks.restore(candidate)
        status = validate(candidate, summary)
        attempts[method] = status
        if status == "ok":
            words = word_count(_plain(candidate))
            if best is None or words > MUCH_LONGER * best[0]:
                best = (words, method, candidate)
    if best:
        _, method, body = best
        found = not summary or _contains_first_sentence(_plain(body), _plain(summary))
        return Extraction(ok=True, method=method, status="ok", html=body, attempts=attempts,
                          warning=None if found else "summary_not_found")
    worst = next((s for s in attempts.values() if s != "empty"), "failed")
    return Extraction(ok=False, method=None, status=worst, attempts=attempts)


def validate(candidate_html: str, summary: str | None) -> str:
    """'ok' or the reason the candidate looks wrong."""
    soup = BeautifulSoup(candidate_html, "lxml")
    text = soup.get_text(" ", strip=True)
    words = word_count(text)
    if words < FULL_TEXT_WORDS:
        return "too_short"                      # a teaser or just navigation
    summary_text = _plain(summary) if summary else ""
    if summary_text and words < 2 * word_count(summary_text):
        return "shorter_than_expected"          # barely longer than the feed's summary
    link_words = sum(word_count(a.get_text(" ", strip=True)) for a in soup.find_all("a"))
    if words and link_words / words > 0.4:
        return "too_many_links"                 # looks like a list page or navigation
    return "ok"


# ---------- extractors ----------

def _trafilatura(html: str, url: str) -> str | None:
    out = trafilatura.extract(html, url=url, output_format="html", include_formatting=True,
                              include_links=True, include_images=True, include_tables=True,
                              favor_recall=True)
    return _restore_inline_code(out) if out else None


def _restore_inline_code(html: str) -> str:
    """trafilatura writes inline code as <pre> inside <p>. HTML parsers close the <p> there,
    which cuts the sentence in pieces, so turn those back into <code>."""
    soup = BeautifulSoup(html, "html.parser")                # unlike lxml, keeps <pre> inside <p>
    for pre in soup.find_all("pre"):
        if pre.find("pre") or pre.find_parent("pre"):
            continue                                         # nested <pre><pre> is a real code block
        one_line = "\n" not in pre.get_text().strip()
        if pre.find_parent(["p", "h1", "h2", "h3", "h4", "h5", "h6", "a"]) or (
                one_line and pre.find_parent(["li", "td", "th", "dt", "dd"])):
            pre.name = "code"
    return str(soup)


def _readability(html: str, url: str) -> str | None:
    try:
        return Document(html, url=url).summary(html_partial=True)
    except Exception:
        return None


def _selector(html: str, selector: str) -> str | None:
    node = BeautifulSoup(html, "lxml").select_one(selector)
    return str(node) if node else None


# ---------- helpers ----------

def is_full_text(html_or_text: str | None) -> bool:
    """Is this long enough to be the article itself? Some feeds put the whole post in <summary>."""
    return bool(html_or_text) and word_count(_plain(html_or_text)) >= FULL_TEXT_WORDS


def _json_ld_date(soup: BeautifulSoup) -> str | None:
    """datePublished of the first article-like object in the page's JSON-LD."""
    def walk(node):
        if isinstance(node, list):
            for n in node:
                yield from walk(n)
        elif isinstance(node, dict):
            types = node.get("@type") or []
            types = types if isinstance(types, list) else [types]
            if any(str(t).endswith(("Article", "Posting")) for t in types) and node.get("datePublished"):
                yield str(node["datePublished"])
            yield from walk(list(node.values()))

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        for date in walk(data):
            try:
                datetime.fromisoformat(date.replace("Z", "+00:00"))
            except ValueError:
                continue                                     # Discord: "Apr 28, 2026"
            return date
    return None


def _date_near_title(soup: BeautifulSoup) -> str | None:
    """Last resort: a line reading exactly "June 9, 2026" shortly after the <h1> (Discord)."""
    h1 = soup.find("h1")
    if not h1:
        return None
    lines = (s.strip() for s in h1.find_all_next(string=True))
    for _, line in zip(range(25), (s for s in lines if s)):
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(line, fmt).date().isoformat()
            except ValueError:
                pass
    return None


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
