export type State = "inbox" | "later" | "read" | "archived";
export type Action = "archive" | "later" | "inbox" | "mark-read" | "star" | "unstar";

export interface Item {
  id: string;
  url: string;
  title: string;
  author: string | null;
  summary: string | null;
  published_at: string | null;
  source: { slug: string; name: string };
  tier: string;
  lang: string | null;
  external_id: string | null;
  state: State;
  starred: boolean;
  has_full_text: boolean;
  minutes: number | null;
  progress: number;
}

export interface Highlight {
  id: string;
  item_id: string;
  paragraph_id: string;
  /** Offsets count Unicode code points in the paragraph's text. */
  start: number;
  end: number;
  text: string;
  note: string | null;
}
export type NewHighlight = Pick<Highlight, "paragraph_id" | "start" | "end" | "text">;

export interface Article extends Item {
  content_html: string | null;
  highlights: Highlight[];
}

/** In a snippet, matches are between \x02 and \x03. */
export type Hit = Item & { snippet?: string };
export type HighlightHit = Highlight & { title: string };

export interface Source {
  slug: string;
  name: string;
  tier: string;
  enabled: boolean;
  items: number;
}

export type Counts = Record<State | "starred", number>;

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, init);
  if (!res.ok) {
    const detail = await res.json().then((b) => b.detail, () => null);
    throw new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

/** Kind of device, recorded with every event. An iPad calls itself a Mac, but has a touch screen. */
export const DEVICE = (() => {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iphone";
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "ipad";
  return /Android/.test(ua) ? "android" : /Macintosh/.test(ua) ? "mac" : /Windows/.test(ua) ? "windows" : "other";
})();

const post = <T>(path: string, body: unknown = {}) =>
  call<T>(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Reader-Device": DEVICE }, body: JSON.stringify(body) });

export const api = {
  items: (params: URLSearchParams, signal?: AbortSignal) =>
    call<{ items: Item[]; next_cursor: string | null }>(`/items?${params}`, { signal }),
  item: (id: string, signal?: AbortSignal) => call<Article>(`/items/${encodeURIComponent(id)}`, { signal }),
  counts: () => call<Counts>("/counts"),
  sources: () => call<Source[]>("/sources"),
  search: (q: string, signal?: AbortSignal) =>
    call<{ items: Hit[]; highlights: HighlightHit[] }>(`/search?q=${encodeURIComponent(q)}`, { signal }),
  highlight: (item: string, h: NewHighlight) => post<Highlight>(`/items/${encodeURIComponent(item)}/highlights`, h),
  editNote: (id: string, note: string) => post<Highlight>(`/highlights/${id}/edit-note`, { note: note.trim() || null }),
  deleteHighlight: (id: string) => post<void>(`/highlights/${id}/delete`),
  import: (what: { url: string } | { arxiv_id: string }) => post<{ status: string; item: Item }>("/import", what),
  act: (id: string, action: Action) => post<Item>(`/items/${encodeURIComponent(id)}/${action}`),
};
