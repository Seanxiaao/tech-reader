import { useEffect, useRef } from "react";

/** Single-key shortcuts. Ignored while typing and with Cmd/Ctrl/Alt, so browser shortcuts keep working. */
export function useKeys(keys: Record<string, (() => void) | undefined>) {
  const latest = useRef(keys);
  latest.current = keys;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.isComposing || e.defaultPrevented) return;
      const el = e.target as HTMLElement;
      if (document.querySelector("dialog[open]")) return;
      if (el.closest("input, textarea, select, [contenteditable]")) return;
      if (e.key === "Enter" && el.closest("a, button")) return; // the focused control handles it
      const run = latest.current[e.key];
      if (!run) return;
      e.preventDefault();
      run();
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
}
