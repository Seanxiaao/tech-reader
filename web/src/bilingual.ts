import { math, outside } from "./content";

/** Block's pid -> its Chinese as HTML, which the server built from the article's own tags. */
export type Translations = Record<string, string>;

/**
 * Show each translation below its block, or remove them all. Added elements have no data-pid, so
 * highlights and questions keep to the original. What is being read stays where it is on screen.
 */
export function showChinese(root: HTMLElement, translations: Translations | undefined) {
  const pane = root.closest<HTMLElement>(".reader");
  const top = pane?.getBoundingClientRect().top ?? 0;
  const originals = [...root.querySelectorAll<HTMLElement>(":scope > [data-pid]")];
  const anchor = pane && pane.scrollTop > 0
    ? originals.find((b) => !b.hidden && b.getBoundingClientRect().bottom > top + 60) : undefined;
  const before = anchor?.getBoundingClientRect().top ?? 0;

  if (!translations) root.querySelectorAll(":scope > .zh").forEach((el) => el.remove());
  else for (const block of originals) {
    const html = translations[block.dataset.pid!];
    if (!html || block.hidden || block.nextElementSibling?.classList.contains("zh")) continue;
    // The same tag, so it gets the same style; a caption goes below its figure.
    const el = document.createElement(block.tagName === "FIGURE" ? "div" : block.tagName);
    el.className = "zh";
    el.lang = "zh-CN";
    for (const name of ["list", "level"]) if (block.dataset[name]) el.dataset[name] = block.dataset[name]; // indented alike, no second bullet
    if (block.tagName === "FIGURE") el.dataset.caption = "";
    el.innerHTML = html;
    math(el);
    outside(el);
    block.after(el);
  }
  if (anchor) pane!.scrollTop += anchor.getBoundingClientRect().top - before;
}
