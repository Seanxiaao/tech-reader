import { useCallback, useEffect, useState } from "react";
import type { State } from "./api";
import { keepPage } from "./place";

export type View = State | "starred";
export const VIEWS: { id: View; name: string }[] = [
  { id: "inbox", name: "收件箱" },
  { id: "later", name: "稍后读" },
  { id: "read", name: "已读" },
  { id: "archived", name: "归档" },
  { id: "starred", name: "收藏" },
];

/** Everything the address bar holds, so reload and the back button work. */
export interface Route {
  view: View;
  source: string;
  tier: string;
  lang: string;
  item: string;
  /** A search replaces the view while it is not empty. */
  q: string;
  /** Highlight to scroll to in the open item. */
  mark: string;
}

function parse(): Route {
  const q = new URLSearchParams(location.search);
  const view = VIEWS.find((v) => v.id === q.get("view"))?.id ?? "inbox";
  const get = (k: string) => q.get(k) ?? "";
  return { view, source: get("source"), tier: get("tier"), lang: get("lang"), item: get("item"), q: get("q"), mark: get("mark") };
}

function href(r: Route): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(r)) if (v && !(k === "view" && v === "inbox")) q.set(k, v);
  return q.size ? `/?${q}` : "/";
}

export function useRoute() {
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const back = () => setRoute(parse());
    addEventListener("popstate", back);
    return () => removeEventListener("popstate", back);
  }, []);
  useEffect(keepPage, [route]);
  const go = useCallback((change: Partial<Route>, replace = false) => {
    const next = { ...parse(), mark: "", ...change };
    history[replace ? "replaceState" : "pushState"](null, "", href(next));
    setRoute(next);
  }, []);
  return [route, go] as const;
}

/** Query for GET /api/items. */
export function listParams(r: Route): URLSearchParams {
  const q = new URLSearchParams();
  if (r.view === "starred") q.set("starred", "true");
  else q.set("state", r.view);
  for (const k of ["source", "tier", "lang"] as const) if (r[k]) q.set(k, r[k]);
  return q;
}
