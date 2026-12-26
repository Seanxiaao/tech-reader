"""Carry images and math through the extractors.

trafilatura and readability drop many figures (<figure><div><img>, <picture>) and mangle
rendered math. So before extraction each image or formula is replaced by a one-word marker.
Markers inside the article survive as ordinary text, markers in navigation go away with it,
and `restore` puts clean HTML back in place of the ones that are left.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

_MARK = re.compile(r"zq(?:img|tex)\d+qz")
_BLOCKED = ["script", "style", "pre", "code", "textarea", "title", "head"]
_INLINE_PARENTS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "a", "span", "li", "td", "th", "dt", "dd", "button"]
ENOUGH_PX = 1400             # twice the width of the reading column, for high-density screens
_PHRASING = {"a", "b", "br", "code", "em", "i", "span", "strong", "sub", "sup"}
MIN_IMAGE_PX = 48            # smaller is an icon, an avatar or a tracking pixel

# $$..$$, \[..\], \(..\), and $..$ by pandoc's rule: no space just inside the dollars and no
# digit after the closing one, so "$5 and $10" is left alone.
_TEX = re.compile(r"\$\$(?P<d1>.+?)\$\$|\\\[(?P<d2>.+?)\\\]|\\\((?P<i1>.+?)\\\)"
                  r"|(?<![\\$\w])\$(?P<i2>[^\s$](?:[^$]*?[^\s$\\])?)\$(?![\d$])", re.S)
_SCREEN_READER = re.compile(r"^(sr-only|visually-hidden|screen-reader-text)$")
_MATH_LIBRARY = re.compile(r"katex|mathjax", re.I)


class Placeholders:
    def __init__(self, url: str) -> None:
        self.url = url
        self.html: dict[str, str] = {}

    # ---------- before extraction ----------

    def hide(self, html: str) -> str:
        soup = BeautifulSoup(html, "lxml")
        for el in soup.find_all(class_=_SCREEN_READER):      # "(opens in a new window)" in OpenAI links
            if not el.decomposed and not el.find(["p", "img", "math"]):
                el.decompose()
        self._hide_rendered_math(soup)
        if _MATH_LIBRARY.search(html):                       # otherwise a dollar sign is just money
            self._hide_tex_source(soup)
        self._wrap_lone_math(soup)
        for ol in soup.find_all("ol", start=re.compile(r"^\d+$")):    # trafilatura drops the attribute
            first = ol.find("li")
            if first and ol["start"] != "1":
                first.insert(0, f"zqstart{ol['start']}qz ")
        self._hide_images(soup)
        return str(soup)

    def _mark(self, kind: str, html: str) -> str:
        mark = f"zq{kind}{len(self.html)}qz"
        self.html[mark] = html
        return mark

    def _tex(self, tex: str, *, display: bool) -> str:
        # The LaTeX is the element's text, so it is searchable and has a length for highlights.
        span = BeautifulSoup("", "lxml").new_tag("span")
        span["data-math"] = "display" if display else "inline"
        span.string = " ".join(tex.split())
        return self._mark("tex", str(span))

    def _hide_rendered_math(self, soup: BeautifulSoup) -> None:
        for math in soup.find_all("math"):
            note = math.find("annotation", encoding="application/x-tex")
            # Hugging Face drops the <annotation> tag but keeps its text inside <math>.
            tex = note.get_text() if note else "".join(math.find_all(string=True, recursive=False))
            if not tex.strip():
                continue
            outer = math.find_parent(class_="katex") or math
            shown = outer.find_parent(class_="katex-display")
            display = shown is not None or math.get("display") == "block"
            (shown or outer).replace_with(f" {self._tex(tex, display=True)} " if display
                                          else self._tex(tex, display=False))

    def _hide_tex_source(self, soup: BeautifulSoup) -> None:
        def swap(m: re.Match) -> str:
            display = m["d1"] or m["d2"]
            return self._tex(display or m["i1"] or m["i2"], display=bool(display))

        for node in soup.find_all(string=lambda s: s and ("$" in s or "\\" in s)):
            if type(node) is NavigableString and not node.find_parent(_BLOCKED):
                new = _TEX.sub(swap, str(node))
                if new != node:
                    node.replace_with(new)

    def _wrap_lone_math(self, soup: BeautifulSoup) -> None:
        """trafilatura drops text lying directly in a <div>, which is where display math often is."""
        for node in soup.find_all(string=_MARK):
            if not _MARK.sub("", node).strip() and not node.find_parent(_INLINE_PARENTS):
                beside = [s for s in (node.previous_sibling, node.next_sibling)
                          if s is not None and (s.name in _PHRASING if isinstance(s, Tag) else s.strip())]
                if not beside:                               # else it is part of a sentence
                    node.wrap(soup.new_tag("p"))

    def _hide_images(self, soup: BeautifulSoup) -> None:
        seen: set[str] = set()                               # <noscript> repeats lazy-loaded images
        for img in soup.find_all("img"):
            if img.decomposed or img.parent is None:
                continue
            if "emoji" in " ".join(img.get("class") or []) and img.get("alt"):
                img.replace_with(img["alt"])
                continue
            src = _image_url(img, self.url)
            if not src or _is_decoration(img, src) or (img.find_parent("noscript") and src in seen):
                img.decompose()
                continue
            seen.add(src)
            clean = soup.new_tag("img", src=src, alt=img.get("alt") or "")
            for side in ("width", "height"):
                if str(img.get(side, "")).isdigit():
                    clean[side] = img[side]
            img.replace_with(clean)
            clean["data-clean"] = "1"

        for figure in soup.find_all("figure"):
            images = figure.find_all("img", attrs={"data-clean": True})
            if not images or figure.find(["pre", "table", "figure"]):
                continue                                     # wraps more than pictures
            caption = figure.find("figcaption")
            words = len(figure.get_text().split()) - (len(caption.get_text().split()) if caption else 0)
            if words > 40:
                continue                                     # real text beside the caption: don't lose it
            body = "".join(_img(i) for i in images)
            if caption:
                body += f"<figcaption>{caption.decode_contents()}</figcaption>"
            self._replace(soup, figure, f"<figure>{body}</figure>")

        for img in soup.find_all("img", attrs={"data-clean": True}):
            node: Tag = img.find_parent("picture") or img
            link = node.parent
            if link and link.name == "a" and not link.get_text(strip=True) and len(link.find_all("img")) == 1:
                node = link                                  # a link to the full-size image
            self._replace(soup, node, _img(img))

    def _replace(self, soup: BeautifulSoup, node: Tag, html: str) -> None:
        mark = self._mark("img", html)
        if node.find_parent(_INLINE_PARENTS):
            node.replace_with(f" {mark} ")
        else:
            p = soup.new_tag("p")
            p.string = mark
            node.replace_with(p)

    # ---------- after extraction ----------

    def restore(self, html: str) -> str:
        html = re.sub(r"<ol[^>]*>(\s*<li[^>]*>\s*(?:<p[^>]*>\s*)?)zqstart(\d+)qz\s*", r'<ol start="\2">\1', html)
        html = re.sub(r"zqstart\d+qz\s*", "", html)
        # A paragraph holding nothing but a figure becomes the figure.
        html = re.sub(r"<p>\s*(zqimg\d+qz)\s*</p>", lambda m: self._restore_alone(m[1]), html)
        for _ in range(3):                                   # captions can hold math
            html, n = _MARK.subn(lambda m: self._restore_inline(m[0]), html)
            if not n:
                break
        return html

    def _restore_alone(self, mark: str) -> str:
        body = self.html.get(mark, "")
        return body if body.startswith("<figure") else f"<p>{body}</p>"

    def _restore_inline(self, mark: str) -> str:
        body = self.html.get(mark, "")
        if body.startswith("<figure"):                       # not allowed inside a paragraph
            body = re.sub(r"</?fig(?:ure|caption)>", " ", body)
        return body


def _img(img: Tag) -> str:
    del img["data-clean"]
    out = str(img)
    img["data-clean"] = "1"
    return out


def _image_url(img: Tag, base: str) -> str | None:
    """The real address. `src` may be a thumbnail (DeepMind) or a lazy-loading stand-in, so a
    srcset is preferred; Medium has the address only in <source srcset>."""
    candidates = [_pick_size(img.get("srcset") or img.get("data-srcset")),
                  img.get("src"), img.get("data-src"), img.get("data-lazy-src"), img.get("data-original")]
    picture = img.find_parent("picture")
    if picture:
        candidates += [_pick_size(s.get("srcset") or s.get("data-srcset")) for s in picture.find_all("source")]
    for c in candidates:
        if c and c.strip() and not c.strip().startswith(("data:", "blob:", "about:")):
            try:
                url = urljoin(base, c.strip())
            except ValueError:
                continue
            if url.startswith(("http://", "https://")):
                return url
    return None


def _pick_size(srcset: str | None) -> str | None:
    """The smallest candidate that is at least ENOUGH_PX wide, or else the largest."""
    sizes = []
    # URLs may hold commas (Medium, Cloudflare), so split only where the next URL starts.
    for url, n, unit in re.findall(r"(\S+?)(?:\s+([\d.]+)([wx]))?\s*(?:,\s+|,(?=https?:|/)|$)", srcset or ""):
        if url:
            sizes.append((float(n or 1) * (1 if unit == "w" else ENOUGH_PX / 2), url))
    enough = [s for s in sizes if s[0] >= ENOUGH_PX]
    return (min(enough) if enough else max(sizes))[1] if sizes else None


def _is_decoration(img: Tag, src: str) -> bool:
    for side in ("width", "height"):
        value = str(img.get(side, "")).removesuffix("px")
        if value.isdigit() and int(value) < MIN_IMAGE_PX:
            return True
    return "avatar" in f"{src} {' '.join(img.get('class') or [])}".lower()
