import { useLayoutEffect, type RefObject } from "react";

/** Where the reader was, kept on this device only. */

const read = <T>(key: string, empty: T): T => {
  try {
    return JSON.parse(localStorage.getItem(key) ?? "") as T;
  } catch {
    return empty;
  }
};
const write = (key: string, value: unknown) => {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch { /* storage is full or off: only the place is lost */ }
};

// ---------- which page: for the installed app, which has no address bar and always starts at "/" ----------

const installed = () => matchMedia("(display-mode: standalone)").matches
  || (navigator as { standalone?: boolean }).standalone === true; // iOS

export function keepPage() {
  if (installed()) write("page", location.search);
}

/** Before the first render: open what was open, with the list behind it for the back gesture. */
export function resumePage() {
  if (!installed() || location.search) return;
  const last = new URLSearchParams(read("page", ""));
  const item = last.get("item");
  last.delete("item");
  last.delete("mark");
  if (last.size) history.replaceState(null, "", `/?${last}`);
  if (!item) return;
  last.set("item", item);
  history.pushState(null, "", `/?${last}`);
}

// ---------- how far into an article ----------

/** The block at the top of the pane, and how many pixels below the pane's top it starts. */
interface Spot { pid: string; down: number }
const KEEP = 300; // articles
const EDGE = 60; // the bar at the top of the pane covers about this much

/** Open an article where it was left. Not when it was left at its start or its end, or if `off`. */
export function useSpot(id: string, ready: boolean, off: boolean, pane: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const box = pane.current;
    if (!ready || !box) return;
    const top = () => box.getBoundingClientRect().top;
    const blocks = () => [...box.querySelectorAll<HTMLElement>(".content > [data-pid]:not([hidden])")];

    const save = () => {
      const { [id]: _, ...others } = read<Record<string, Spot>>("spots", {});
      const all = blocks();
      const end = all.at(-1)?.getBoundingClientRect().bottom ?? 0;
      const at = all.findLast((b) => b.getBoundingClientRect().top <= top() + EDGE);
      const spots = Object.entries(others).slice(-KEEP);
      if (at && box.scrollTop > 100 && end > box.getBoundingClientRect().bottom)
        spots.push([id, { pid: at.dataset.pid!, down: Math.round(at.getBoundingClientRect().top - top()) }]);
      write("spots", Object.fromEntries(spots));
    };

    const spot = off ? undefined : read<Record<string, Spot>>("spots", {})[id];
    const restore = () => {
      const block = spot && blocks().find((b) => b.dataset.pid === spot.pid);
      if (block) box.scrollTop += block.getBoundingClientRect().top - top() - spot.down;
    };
    restore();
    // Images that load above the place push it down, until the reader takes over.
    const settle = new AbortController();
    if (spot) {
      box.addEventListener("load", restore, { capture: true, signal: settle.signal });
      for (const type of ["wheel", "touchstart", "pointerdown", "keydown"])
        addEventListener(type, () => settle.abort(), { capture: true, passive: true, signal: settle.signal });
    }

    let timer: ReturnType<typeof setTimeout>;
    const scrolled = () => {
      clearTimeout(timer);
      timer = setTimeout(save, 200);
    };
    box.addEventListener("scroll", scrolled, { passive: true });
    return () => {
      settle.abort();
      clearTimeout(timer);
      box.removeEventListener("scroll", scrolled);
    };
  }, [id, ready, off, pane]);
}
