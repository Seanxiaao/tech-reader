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

export interface Message { role: "user" | "assistant"; text: string }
/** Questions about a passage and the model's answers. */
export interface Chat { id: string; item_id: string; parts: NewHighlight[]; messages: Message[] }

export interface Article extends Item {
  content_html: string | null;
  highlights: Highlight[];
  chats: Chat[];
  /** Chinese by paragraph id, and how many paragraphs still need it. */
  translations: Record<string, string>;
  untranslated: number;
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

async function request(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(`/api${path}`, init);
  if (!res.ok) {
    const detail = await res.json().then((b) => b.detail, () => null);
    throw new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
  }
  return res;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await request(path, init);
  return res.status === 204 ? (undefined as T) : res.json();
}

/** Kind of device, recorded with every event. An iPad calls itself a Mac, but has a touch screen. */
export const DEVICE = (() => {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iphone";
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "ipad";
  return /Android/.test(ua) ? "android" : /Macintosh/.test(ua) ? "mac" : /Windows/.test(ua) ? "windows" : "other";
})();

const json = (body: unknown): RequestInit =>
  ({ method: "POST", headers: { "Content-Type": "application/json", "X-Reader-Device": DEVICE }, body: JSON.stringify(body) });
const post = <T>(path: string, body: unknown = {}) => call<T>(path, json(body));

const ASK_ERRORS: Record<string, string> = {
  signed_out: "ChatGPT 的登录已失效。在终端运行 reader chatgpt sign-in 重新登录。",
  limit: "ChatGPT 套餐里能用的额度用完了，过一会儿再试。",
  refused: "ChatGPT 拒绝了这次请求",
  unavailable: "暂时连不上 ChatGPT，稍后再试。",
};

interface Line { delta?: string; chat?: Chat; error?: string; detail?: string; pid?: string; html?: string; done?: boolean; untranslated?: number }

/** Read an answer that comes as one JSON object per line, until `onLine` returns something. */
async function stream<T>(path: string, body: unknown, onLine: (line: Line) => T | undefined, signal: AbortSignal): Promise<T> {
  const res = await request(path, { ...json(body), signal });
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) throw new Error("连接中断了，请再试一次。");
    const lines = (rest + decoder.decode(value, { stream: true })).split("\n");
    rest = lines.pop()!;
    for (const line of lines) {
      const got = JSON.parse(line) as Line;
      if (got.error) throw new Error(got.error === "refused" ? `${ASK_ERRORS.refused}：${got.detail}` : ASK_ERRORS[got.error] ?? got.detail);
      const result = onLine(got);
      if (result !== undefined) return result;
    }
  }
}

/** Resolves with the stored conversation once the answer is complete. `onText` gets the answer so far. */
function ask(path: string, body: unknown, onText: (text: string) => void, signal: AbortSignal): Promise<Chat> {
  let text = "";
  return stream(path, body, (line) => {
    if (line.delta) onText((text += line.delta));
    return line.chat;
  }, signal);
}

export const api = {
  items: (params: URLSearchParams, signal?: AbortSignal) =>
    call<{ items: Item[]; next_cursor: string | null }>(`/items?${params}`, { signal }),
  item: (id: string, signal?: AbortSignal) => call<Article>(`/items/${encodeURIComponent(id)}`, { signal }),
  counts: () => call<Counts>("/counts"),
  sources: () => call<Source[]>("/sources"),
  search: (q: string, signal?: AbortSignal) =>
    call<{ items: Hit[]; highlights: HighlightHit[] }>(`/search?q=${encodeURIComponent(q)}`, { signal }),
  highlight: (item: string, h: NewHighlight) => post<Highlight>(`/items/${encodeURIComponent(item)}/highlights`, h),
  canAsk: () => call<{ ready: boolean }>("/ask"),
  ask: (item: string, parts: NewHighlight[], question: string, onText: (text: string) => void, signal: AbortSignal) =>
    ask(`/items/${encodeURIComponent(item)}/ask`, { parts, question }, onText, signal),
  askMore: (chat: string, question: string, onText: (text: string) => void, signal: AbortSignal) =>
    ask(`/chats/${chat}/ask`, { question }, onText, signal),
  /** Translate what is missing. Resolves with how many paragraphs could not be. */
  translate: (item: string, onBlock: (pid: string, html: string) => void, signal: AbortSignal) =>
    stream(`/items/${encodeURIComponent(item)}/translate`, {}, (line) => {
      if (line.pid) onBlock(line.pid, line.html ?? "");
      return line.done ? line.untranslated ?? 0 : undefined;
    }, signal),
  deleteChat: (id: string) => post<void>(`/chats/${id}/delete`),
  editNote: (id: string, note: string) => post<Highlight>(`/highlights/${id}/edit-note`, { note: note.trim() || null }),
  deleteHighlight: (id: string) => post<void>(`/highlights/${id}/delete`),
  import: (what: { url: string } | { arxiv_id: string }) => post<{ status: string; item: Item }>("/import", what),
  act: (id: string, action: Action) => post<Item>(`/items/${encodeURIComponent(id)}/${action}`),
};
