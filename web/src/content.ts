import hljs from "highlight.js/lib/common";
import katex from "katex";
import "katex/dist/katex.min.css";

export function math(root: HTMLElement) {
  for (const el of root.querySelectorAll<HTMLElement>("[data-math]")) {
    const tex = el.textContent ?? "";
    el.dataset.tex = tex;
    katex.render(tex, el, { displayMode: el.dataset.math === "display", throwOnError: false, strict: false });
  }
}

/** Links leave the reader open. */
export function outside(root: HTMLElement) {
  for (const a of root.querySelectorAll("a")) {
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  }
}

/**
 * Finish an article's HTML after it is in the page: formulas, code colours, links.
 *
 * Each block's textContent equals the paragraph text on the server, which highlight offsets
 * rely on. Only math changes it, so the LaTeX is kept in data-tex.
 */
export function dress(root: HTMLElement, title: string) {
  math(root);
  for (const code of root.querySelectorAll<HTMLElement>("pre > code")) {
    const text = code.textContent ?? "";
    if (text.length > 20_000) continue; // guessing the language of huge listings is slow
    const guess = hljs.highlightAuto(text);
    if (guess.relevance >= 5) code.innerHTML = guess.value;
  }
  outside(root);
  for (const img of root.querySelectorAll("img")) img.loading = "lazy";

  // Many pages repeat their title as the first heading.
  const first = root.querySelector<HTMLElement>(":scope > [data-pid]");
  const plain = (s: string | null) => (s ?? "").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  if (first && /^H[12]$/.test(first.tagName) && plain(first.textContent) === plain(title)) first.hidden = true;
}
