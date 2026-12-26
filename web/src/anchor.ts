import type { Highlight, NewHighlight } from "./api";

/**
 * Between what is selected on the page and offsets in a paragraph's stored text.
 *
 * The text is the block's textContent, with each formula as its LaTeX (`data-tex`) instead of
 * what KaTeX draws. A formula is all or nothing. Offsets are code points, as in Python, while
 * JavaScript strings count UTF-16 units: an emoji is 1 there and 2 here.
 */
interface Piece {
  node: Text | HTMLElement; // a text node, or a whole formula
  text: string;
}

const length = (s: string) => {
  let n = 0;
  for (const _ of s) n++;
  return n;
};

function pieces(block: HTMLElement): Piece[] {
  const out: Piece[] = [];
  const walk = (node: Node) => {
    if (node instanceof Text) out.push({ node, text: node.data });
    else if (node instanceof HTMLElement && node.dataset.tex !== undefined) out.push({ node, text: node.dataset.tex });
    else node.childNodes.forEach(walk);
  };
  walk(block);
  return out;
}

/** One entry per paragraph that the range touches, without spaces at either end. */
export function fromRange(root: HTMLElement, range: Range): NewHighlight[] {
  const out: NewHighlight[] = [];
  for (const block of root.querySelectorAll<HTMLElement>(":scope > [data-pid]")) {
    if (block.hidden || !range.intersectsNode(block)) continue;
    let before = "";
    let text = "";
    for (const { node, text: whole } of pieces(block)) {
      let from = whole.length;
      let to = whole.length;
      if (range.intersectsNode(node)) {
        from = node === range.startContainer ? range.startOffset : 0;
        to = node === range.endContainer ? range.endOffset : whole.length;
      }
      if (!text) before += whole.slice(0, from);
      text += whole.slice(from, to);
    }
    const lead = text.length - text.trimStart().length;
    before += text.slice(0, lead);
    text = text.trim();
    if (!text) continue;
    const start = length(before);
    out.push({ paragraph_id: block.dataset.pid!, start, end: start + length(text), text });
  }
  return out;
}

/** Show the highlights as <mark data-highlight="id">, replacing any shown before. */
export function paint(root: HTMLElement, highlights: Highlight[]) {
  for (const mark of root.querySelectorAll("mark[data-highlight]")) {
    const parent = mark.parentNode!;
    mark.replaceWith(...mark.childNodes);
    parent.normalize();
  }
  for (const h of highlights) {
    const block = root.querySelector<HTMLElement>(`:scope > [data-pid="${CSS.escape(h.paragraph_id)}"]`);
    if (!block) continue;
    let at = 0;
    let first = true;
    for (const { node, text } of pieces(block)) {
      const from = Math.max(h.start - at, 0);
      const to = Math.min(h.end - at, length(text));
      at += length(text);
      if (from >= to) continue;
      let target: Text | HTMLElement = node;
      if (node instanceof Text) {
        const units = (points: number) => [...text].slice(0, points).join("").length;
        const [a, b] = [units(from), units(to)];
        if (b < node.length) node.splitText(b);
        target = a > 0 ? node.splitText(a) : node;
      }
      const mark = document.createElement("mark");
      mark.dataset.highlight = h.id;
      if (h.note) mark.title = h.note;
      if (first) mark.tabIndex = 0; // one stop per highlight for the keyboard
      first = false;
      target.replaceWith(mark);
      mark.append(target);
    }
  }
}
