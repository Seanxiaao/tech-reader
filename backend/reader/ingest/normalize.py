"""Turn extracted HTML into a flat list of blocks, each with a stable id (N-1).

pid = "p<index>-<first 8 hex of sha1(normalized text)>". Re-extracting the same article
gives the same pids for unchanged blocks, so highlights keep pointing at the right place;
when a block's text changes, its hash changes and the highlight's quoted text is used to
re-anchor it.

Highlight offsets count characters of a block's `text`, and the browser counts them in what
it shows. So one rule holds for every block: `text` is exactly the textContent of its html.
Whitespace is therefore collapsed in the html itself, not only in the text.

The html comes from other people's pages, so only allowlisted tags and attributes are kept.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
LISTS = {"ul", "ol"}
BLOCK_TAGS = HEADINGS | {"p", "pre", "blockquote", "figure", "table", "dt", "dd"}
# Containers we descend into rather than treat as one block.
CONTAINER_TAGS = {"html", "body", "main", "article", "section", "div", "dl",
                  "header", "footer", "aside"}
# Inside a list item these are blocks of their own; its other content is the item's text.
_SPLIT_LI = LISTS | {"pre", "blockquote", "figure", "table"}

_DROP = ["script", "style", "noscript", "iframe", "object", "embed", "template", "form", "input",
         "button", "select", "textarea", "svg", "video", "audio", "canvas", "link", "meta", "head", "title"]
_INLINE = {"a", "abbr", "b", "br", "cite", "code", "del", "em", "i", "img", "kbd", "mark", "q", "s", "samp",
           "small", "span", "strong", "sub", "sup", "u", "var"}
_INNER_BLOCKS = {"caption", "col", "colgroup", "figcaption", "hr", "li", "tbody", "td", "tfoot", "th",
                 "thead", "tr"}
_ALLOWED = _INLINE | _INNER_BLOCKS | BLOCK_TAGS | LISTS | CONTAINER_TAGS
_ATTRS = {"a": {"href"}, "img": {"src", "alt", "width", "height"}, "span": {"data-math"},
          "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}, "ol": {"start"}}
_BREAKS = (_ALLOWED - _INLINE) | {"br"}      # words on either side of these are separate
_WS = re.compile(r"\s+")


@dataclass
class Block:
    pid: str
    idx: int
    kind: str
    text: str
    html: str


def normalize(html: str, base_url: str = "") -> tuple[str, str, list[Block]]:
    """Returns (content_html with data-pid on each block, plain text, blocks)."""
    soup = BeautifulSoup(html, "lxml")
    root = soup.body or soup
    _sanitize(root, base_url)
    blocks: list[Block] = []
    for el in _walk(root):
        kind = el.name
        if kind == "pre":
            el = _clean_pre(soup, el)
            text = el.get_text()
        else:
            text = _collapse(el)
        if el.find("img") is None and (not text or kind in ("p", "li") and not re.search(r"\w", text)):
            continue                                         # empty, or gallery buttons like "× ❮ ❯"
        idx = len(blocks)
        pid = f"p{idx}-{hashlib.sha1(_WS.sub(' ', text).encode()).hexdigest()[:8]}"
        el["data-pid"] = pid
        blocks.append(Block(pid=pid, idx=idx, kind=kind, text=text, html=str(el)))

    content_html = "\n".join(b.html for b in blocks)
    content_text = "\n\n".join(b.text for b in blocks if b.text)
    return content_html, content_text, blocks


def image_urls(content_html: str | None) -> list[str]:
    """Distinct image addresses in normalized html, in order."""
    imgs = BeautifulSoup(content_html or "", "lxml").find_all("img", src=True)
    return list(dict.fromkeys(i["src"] for i in imgs))


# ---------- cleaning ----------

def _sanitize(root: Tag, base_url: str) -> None:
    for node in root.find_all(string=lambda s: isinstance(s, PreformattedString)):
        node.extract()                                       # comments, doctype, CDATA
    for el in root.find_all(_DROP):
        if not el.decomposed:
            el.decompose()
    for a in root.select("h1 a, h2 a, h3 a, h4 a, h5 a, h6 a"):
        if not re.search(r"\w", a.get_text()) and not a.find("img"):
            a.decompose()                                    # "#" or "¶" permalinks
    for el in root.find_all(True):
        if el.name not in _ALLOWED:
            el.unwrap()
            continue
        keep = _ATTRS.get(el.name, set())
        el.attrs = {k: v for k, v in el.attrs.items() if k in keep}
        for attr, schemes in (("href", ("http://", "https://", "mailto:")), ("src", ("http://", "https://"))):
            if attr in el.attrs:
                url = _absolute(base_url, el[attr])
                if url.lower().startswith(schemes):
                    el[attr] = url
                else:
                    del el[attr]
        if el.name == "img" and "src" not in el.attrs:
            el.decompose()


def _absolute(base: str, url: str) -> str:
    try:
        return urljoin(base, url.strip())
    except ValueError:
        return ""


def _collapse(el: Tag) -> str:
    """Collapse whitespace inside `el` and return its textContent.

    A space goes between words that only a tag boundary separates (<br>, table cells,
    paragraphs of a quote). Code inside the block keeps its line breaks.
    """
    last: NavigableString | None = None                      # last text node kept
    separate = False                                         # crossed a block boundary since then
    for node in list(el.descendants):
        if isinstance(node, Tag):
            separate = separate or node.name in _BREAKS
            continue
        code = node.find_parent("pre") is not None
        if last is not None and not separate:
            separate = _crosses_block_end(last, node, el)
        text = str(node) if code else _WS.sub(" ", node)
        if not text.strip() and not code and (last is None or separate):
            node.extract()                                   # layout whitespace
            continue
        if not code and (last is None or last.endswith((" ", "\n"))):
            text = text.lstrip(" ")
        if not text:
            node.extract()
            continue
        if separate and last is not None and not last.endswith((" ", "\n")) and not text[0].isspace():
            _space_after(last, el)
        last = _set(node, text)
        separate = False
    while last is not None and last != last.rstrip():        # trailing whitespace, maybe over several nodes
        stripped = last.rstrip()
        if stripped:
            _set(last, stripped)
            break
        last.extract()
        last = next(reversed(list(el.find_all(string=True))), None)
    return el.get_text()


def _crosses_block_end(a: NavigableString, b: NavigableString, root: Tag) -> bool:
    b_parents = {id(p) for p in b.parents}
    for p in a.parents:
        if p is root or id(p) in b_parents:
            return False
        if p.name in _BREAKS:
            return True
    return False


def _space_after(node: NavigableString, root: Tag) -> None:
    """Put a space after `node`, outside inline elements such as <a>, <code> or math."""
    spot = node
    while spot.parent is not root and spot.parent.name in _INLINE:
        spot = spot.parent
    spot.insert_after(NavigableString(" "))


def _set(node: NavigableString, text: str) -> NavigableString:
    if text == node:
        return node
    new = NavigableString(text)
    node.replace_with(new)
    return new


def _clean_pre(soup: BeautifulSoup, el: Tag) -> Tag:
    for br in el.find_all("br"):
        br.replace_with("\n")
    pre = soup.new_tag("pre")
    code = soup.new_tag("code")
    code.string = (el.find("pre") or el).get_text().strip("\n")   # trafilatura sometimes nests <pre><pre>
    pre.append(code)
    pre.attrs.update({k: v for k, v in el.attrs.items() if k.startswith("data-")})
    return pre


# ---------- splitting into blocks ----------

def _walk(node: Tag):
    """Yield blocks in order. Text and inline elements lying directly in a container are
    gathered into one paragraph per run, so no text is dropped."""
    run: list = []
    for child in list(node.children):
        is_tag = isinstance(child, Tag)
        is_block = is_tag and child.name in BLOCK_TAGS
        is_container = is_tag and not is_block and (
            child.name in CONTAINER_TAGS | LISTS | {"li"} or child.find(list(BLOCK_TAGS | LISTS)) is not None)
        if not (is_block or is_container):
            run.append(child)
            continue
        yield from _wrap(run, "p")
        run = []
        if is_block:
            yield child
        elif child.name in LISTS:
            yield from _list(child, 1)
        else:
            yield from _walk(child)
    yield from _wrap(run, "p")


def _list(node: Tag, level: int):
    """List items become flat blocks; the list's kind, the number and the nesting level are
    kept as attributes for display: <li data-list="ol" data-n="2" data-level="1">."""
    n = int(node["start"]) if str(node.get("start", "")).isdigit() else 1
    for child in list(node.children):
        if isinstance(child, Tag) and child.name in LISTS:   # a list directly in a list
            yield from _list(child, level + 1)
        elif isinstance(child, Tag) and child.name == "li":
            yield from _item(child, node.name, n, level)
            n += 1
        else:
            yield from _wrap([child], "p")


def _item(li: Tag, kind: str, n: int, level: int):
    first = True
    run: list = []

    def flush():
        nonlocal first, run
        for el in _wrap(run, "li"):
            el["data-list"], el["data-level"] = kind, str(level)
            if first:
                el["data-n"] = str(n)                        # no number: continues the item above
            first = False
            yield el
        run = []

    for child in list(li.children):
        if isinstance(child, Tag) and child.name not in _SPLIT_LI and child.find(list(_SPLIT_LI)):
            child_nodes = list(child.children)               # e.g. <li><div><p>..</p><pre>..</pre></div></li>
        else:
            child_nodes = [child]
        for c in child_nodes:
            if not (isinstance(c, Tag) and c.name in _SPLIT_LI):
                run.append(c)
                continue
            yield from flush()
            if c.name in LISTS:
                yield from _list(c, level + 1)
            else:
                c["data-level"] = str(level)
                yield c
    yield from flush()


def _wrap(run: list, tag: str):
    if any((n.get_text() if isinstance(n, Tag) else str(n)).strip()
           or isinstance(n, Tag) and (n.name == "img" or n.find("img")) for n in run):
        el = BeautifulSoup("", "lxml").new_tag(tag)
        run[0].insert_before(el)
        for n in run:
            el.append(n.extract())
        yield el


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
WORDS_PER_MINUTE = 230
CJK_CHARS_PER_MINUTE = 400


def word_count(text: str) -> int:
    """Words, with Chinese and Japanese characters converted to the number of English words
    that take as long to read. So word_count / WORDS_PER_MINUTE works for any language."""
    cjk = len(_CJK.findall(text))
    return len(re.findall(r"\w+", _CJK.sub(" ", text))) + round(cjk * WORDS_PER_MINUTE / CJK_CHARS_PER_MINUTE)
