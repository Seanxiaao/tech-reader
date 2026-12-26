import { useEffect, useRef, type RefObject } from "react";
import { DEVICE } from "./api";

/** Raw reading signals. The server decides from them what counts as finished. */
type Kind = "impression" | "open" | "open_original" | "read_tick";
interface Event {
  id: string;
  item_id: string;
  type: Kind;
  ts: string;
  value: Record<string, number>;
}

const TICK_MS = 5_000;
const IDLE_MS = 60_000; // no scroll, key or pointer for this long: not reading
const SEND_MS = 15_000;

let queue: Event[] = [];

// crypto.randomUUID exists only on https and localhost, not on http over Tailscale.
const uuid = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");

export function log(item_id: string, type: Kind, value: Record<string, number> = {}) {
  queue.push({ id: uuid(), item_id, type, ts: new Date().toISOString(), value });
}

/** Send what is queued. Events keep their id, so a batch sent twice is stored once. */
export async function send(): Promise<void> {
  const batch = queue.slice(0, 500);
  if (!batch.length) return;
  queue = queue.slice(batch.length);
  try {
    const res = await fetch("/api/events", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ device: DEVICE, events: batch }), keepalive: true,
    });
    if (res.status >= 500) throw new Error(`HTTP ${res.status}`);
  } catch {
    queue = [...batch, ...queue].slice(-5000); // server away: try again later
  }
}

function sendOnLeave() {
  while (queue.length) {
    const batch = queue.slice(0, 200); // beacons are limited to 64 KB
    const body = new Blob([JSON.stringify({ device: DEVICE, events: batch })], { type: "application/json" });
    if (!navigator.sendBeacon("/api/events", body)) return;
    queue = queue.slice(batch.length);
  }
}

setInterval(() => void send(), SEND_MS);
// Runs after the reader's own listener has added its last tick, which is on the document.
addEventListener("visibilitychange", () => document.visibilityState === "hidden" && sendOnLeave());
addEventListener("pagehide", sendOnLeave);

let lastActive = performance.now();
for (const type of ["pointermove", "pointerdown", "keydown", "wheel", "touchmove", "scroll"])
  addEventListener(type, () => void (lastActive = performance.now()), { capture: true, passive: true });

/** Log opening an article and the time spent on it. `onLeave` runs once its events are stored. */
export function useReading(id: string, ready: boolean, pane: RefObject<HTMLElement | null>, onLeave: (id: string) => void) {
  const leave = useRef(onLeave);
  leave.current = onLeave;
  useEffect(() => {
    if (!ready) return;
    log(id, "open");
    lastActive = performance.now();
    let active = 0;
    let deepest = 0;
    let last = performance.now();

    /** How much of the text has come into view, 0 to 1. */
    const look = () => {
      const text = pane.current?.querySelector(".content")?.getBoundingClientRect();
      if (!text?.height) return;
      const bottom = pane.current!.getBoundingClientRect().bottom;
      deepest = Math.max(deepest, Math.min(1, Math.max(0, (bottom - text.top) / text.height)));
    };
    const count = () => {
      const now = performance.now();
      // A long gap means the timer was paused (sleep, background tab), not that someone was reading.
      if (document.visibilityState === "visible" && now - lastActive < IDLE_MS) active += Math.min(now - last, 2000);
      last = now;
      look();
    };
    const tick = () => {
      if (active < 1 || !deepest) return;
      log(id, "read_tick", { active_ms: Math.round(active), scroll: Math.round(deepest * 1000) / 1000 });
      active = 0;
    };
    const timer = setInterval(() => {
      count();
      if (active >= TICK_MS) tick();
    }, 1000);
    const hide = () => {
      if (document.visibilityState === "hidden") {
        active += Math.min(performance.now() - last, 1000);
        last = performance.now();
        tick();
      }
    };
    document.addEventListener("visibilitychange", hide);
    const scrolled = pane.current;
    scrolled?.addEventListener("scroll", look, { passive: true });
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", hide);
      scrolled?.removeEventListener("scroll", look);
      active += Math.min(performance.now() - last, 1000);
      tick();
      void send().then(() => leave.current(id));
    };
  }, [id, ready, pane]);
}

const shown = new Set<string>();

/** Log once per session that an item was half visible in the list for a second. */
export function useImpression(id: string, row: RefObject<HTMLElement | null>) {
  useEffect(() => {
    if (shown.has(id) || !row.current) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const watch = new IntersectionObserver(([entry]) => {
      clearTimeout(timer);
      if (entry?.isIntersecting) timer = setTimeout(() => {
        watch.disconnect();
        if (document.visibilityState !== "visible" || shown.has(id) || row.current?.closest("[inert]")) return;
        shown.add(id);
        log(id, "impression");
      }, 1000);
    }, { threshold: 0.5 });
    watch.observe(row.current);
    return () => {
      clearTimeout(timer);
      watch.disconnect();
    };
  }, [id, row]);
}
