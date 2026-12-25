"""Turn extracted HTML into a flat list of blocks, each with a stable id (N-1).

pid = "p<index>-<first 8 hex of sha1(normalized text)>". Re-extracting the same article
gives the same pids for unchanged blocks, so highlights keep pointing at the right place;
when a block's text changes, its hash changes and the highlight's quoted text is used to
re-anchor it.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup, NavigableString, Tag

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "li", "blockquote",
              "figure", "table", "dt", "dd"}
# Containers we descend into rather than treat as one block.
CONTAINER_TAGS = {"html", "body", "main", "article", "section", "div", "ul", "ol", "dl",
                  "header", "footer", "aside", "span"}
_WS = re.compile(r"\s+")


@dataclass
class Block:
    pid: str
    idx: int
    kind: str
    text: str
    html: str


def normalize(html: str) -> tuple[str, str, list[Block]]:
    """Returns (content_html with data-pid on each block, plain text, blocks)."""
    soup = BeautifulSoup(html, "lxml")
    root = soup.body or soup
    blocks: list[Block] = []
    for el in _walk(root):
        kind = el.name
        if kind == "pre":
            inner = el.find("pre")             # trafilatura sometimes nests <pre><pre>
            text = (inner or el).get_text()
            text = text.strip("\n")
            el = _clean_pre(soup, text)
        else:
            text = _WS.sub(" ", el.get_text(" ", strip=True)).strip()
        if not text and kind != "figure":
            continue
        idx = len(blocks)
        pid = f"p{idx}-{hashlib.sha1(_WS.sub(' ', text).encode()).hexdigest()[:8]}"
        el["data-pid"] = pid
        blocks.append(Block(pid=pid, idx=idx, kind=kind, text=text, html=str(el)))

    content_html = "\n".join(b.html for b in blocks)
    content_text = "\n\n".join(b.text for b in blocks)
    return content_html, content_text, blocks


def _walk(node: Tag):
    for child in node.children:
        if isinstance(child, NavigableString) or not isinstance(child, Tag):
            continue
        if child.name in BLOCK_TAGS:
            yield child
        elif child.name in CONTAINER_TAGS or child.find(list(BLOCK_TAGS)):
            yield from _walk(child)
        elif child.get_text(strip=True):        # stray inline content: wrap it as a paragraph
            yield child.wrap(BeautifulSoup("", "lxml").new_tag("p"))


def _clean_pre(soup: BeautifulSoup, text: str) -> Tag:
    pre = soup.new_tag("pre")
    code = soup.new_tag("code")
    code.string = text
    pre.append(code)
    return pre


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))
