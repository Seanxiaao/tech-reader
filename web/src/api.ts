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

export interface Article extends Item {
  content_html: string | null;
}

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
  return res.json();
}

const post = <T>(path: string, body: unknown = {}) =>
  call<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const api = {
  items: (params: URLSearchParams, signal?: AbortSignal) =>
    call<{ items: Item[]; next_cursor: string | null }>(`/items?${params}`, { signal }),
  item: (id: string, signal?: AbortSignal) => call<Article>(`/items/${encodeURIComponent(id)}`, { signal }),
  counts: () => call<Counts>("/counts"),
  sources: () => call<Source[]>("/sources"),
  act: (id: string, action: Action) => post<Item>(`/items/${encodeURIComponent(id)}/${action}`),
};
