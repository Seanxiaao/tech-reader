import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { api, type Action, type Counts, type HighlightHit, type Hit, type Item, type Source, type State } from "./api";
import { log, useImpression } from "./events";
import { details, TIERS } from "./format";
import { Import } from "./Import";
import { useKeys } from "./keys";
import { Reader } from "./Reader";
import { listParams, useRoute, VIEWS, type View } from "./route";

interface Toast { text: string; undo?: () => void }

const DONE: Record<Action, string> = {
  archive: "已归档", later: "已放入稍后读", inbox: "已移回收件箱", "mark-read": "已标为已读",
  star: "已收藏", unstar: "已取消收藏",
};
/** The action that puts an item back into a state. */
const BACK: Record<State, Action> = { inbox: "inbox", later: "later", read: "mark-read", archived: "archive" };

const belongs = (item: Item, view: View, q: string) =>
  !!q || (view === "starred" ? item.starred : item.state === view);

export function App() {
  const [route, go] = useRoute();
  const { items, setItems, marks, more, loadMore, reload, loading, error } = useItems(listParams(route).toString(), route.q);
  const [selected, setSelected] = useState("");
  const [counts, setCounts] = useState<Counts>();
  const [sources, setSources] = useState<Source[]>([]);
  const [toast, setToast] = useState<Toast>();
  const [importing, setImporting] = useState(false);
  const search = useRef<HTMLInputElement>(null);

  const refreshCounts = useCallback(() => void api.counts().then(setCounts, () => {}), []);
  useEffect(() => {
    refreshCounts();
    api.sources().then(setSources, () => {});
  }, [refreshCounts]);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(undefined), 6000);
    return () => clearTimeout(t);
  }, [toast]);

  const current = route.item || selected;
  const at = items.findIndex((i) => i.id === current);
  const item = items[at];

  // Keep a row selected, and the reader's article selected for when it closes.
  useEffect(() => {
    if (route.item) setSelected(route.item);
    else if (items[0] && !items.some((i) => i.id === selected)) setSelected(items[0].id);
  }, [route.item, items, selected]);
  useEffect(() => {
    if (more && at >= items.length - 5) loadMore();
  }, [at, items.length, more, loadMore]);

  const show = (target: Item | undefined) => {
    if (!target) return;
    if (route.item) go({ item: target.id }, true); // j/k while reading shouldn't pile up history
    else setSelected(target.id);
  };
  const step = (n: number) => show(at < 0 ? items[0] : items[at + n]);

  /** Take an item out of the list, moving on to its neighbour if it was the current one. */
  const drop = (id: string) => {
    const index = items.findIndex((i) => i.id === id);
    if (index < 0) return;
    const next = items[index + 1] ?? items[index - 1];
    setItems((all) => all.filter((i) => i.id !== id));
    if (current !== id) return;
    if (next) show(next);
    else if (route.item) go({ item: "" }, true);
  };

  /** Reading may have finished an article, which moves it from the inbox to "read". */
  const latest = useRef({ route, drop }); // the answer comes after the reader has closed or moved on
  latest.current = { route, drop };
  const settle = async (id: string) => {
    try {
      const { content_html: _, highlights: __, ...now } = await api.item(id);
      refreshCounts();
      const { route, drop } = latest.current;
      if (belongs(now, route.view, route.q)) setItems((all) => all.map((i) => (i.id === id ? { ...i, ...now } : i)));
      else if (route.item !== id) drop(id);
    } catch { /* the list is only a little out of date */ }
  };

  const act = async (target: Item, action: Action) => {
    const index = items.findIndex((i) => i.id === target.id);
    try {
      const updated = await api.act(target.id, action);
      refreshCounts();
      if (!belongs(updated, route.view, route.q)) drop(target.id);
      else setItems((all) => all.map((i) => (i.id === target.id ? { ...i, ...updated } : i)));
      const starring = action === "star" || action === "unstar";
      setToast({
        text: `${DONE[action]}：${target.title}`,
        undo: async () => {
          setToast(undefined);
          try {
            const restored = await api.act(target.id, starring ? (target.starred ? "star" : "unstar") : BACK[target.state]);
            setItems((all) => {
              const rest = all.filter((i) => i.id !== target.id);
              return index >= 0 ? rest.toSpliced(index, 0, restored) : rest;
            });
            show(restored);
            refreshCounts();
          } catch (e) {
            setToast({ text: `撤销失败：${(e as Error).message}` });
          }
        },
      });
    } catch (e) {
      setToast({ text: `操作失败：${(e as Error).message}` });
    }
  };
  const press = (action: Action, back: Action, isOn: (i: Item) => boolean) => () => {
    if (item) void act(item, isOn(item) ? back : action);
  };

  useKeys({
    j: () => step(1),
    k: () => step(-1),
    Enter: route.item ? undefined : () => item && go({ item: item.id }),
    Escape: () => {
      const selection = getSelection();
      if (route.item && selection && !selection.isCollapsed) selection.removeAllRanges();
      else if (route.item) go({ item: "" });
      else if (route.q) go({ q: "" });
    },
    "/": () => search.current?.select(),
    e: press("archive", "inbox", (i) => i.state === "archived"),
    l: press("later", "inbox", (i) => i.state === "later"),
    m: press("mark-read", "inbox", (i) => i.state === "read"),
    s: press("star", "unstar", (i) => i.starred),
    o: () => {
      if (!item) return;
      log(item.id, "open_original");
      window.open(item.url, "_blank", "noopener,noreferrer");
    },
  });

  const tiers = [...new Set(sources.map((s) => s.tier))];
  return (
    <div className="app">
      <aside className="side">
        <SearchBox input={search} q={route.q} onSearch={(q) => go({ q, item: "" }, !!route.q)} />
        <nav>
          {VIEWS.map((v) => (
            <button key={v.id} aria-current={(!route.q && route.view === v.id) || undefined}
              onClick={() => go({ view: v.id, item: "", q: "" })}>
              {v.name}<span className="count">{counts?.[v.id] || ""}</span>
            </button>
          ))}
        </nav>
        <button className="import" onClick={() => setImporting(true)}>+ 导入文章</button>
        <div className="filters">
          <Filter name="来源" value={route.source} onChange={(source) => go({ source, item: "", q: "" })}
            options={sources.map((s) => [s.slug, s.name])} />
          <Filter name="层级" value={route.tier} onChange={(tier) => go({ tier, item: "", q: "" })}
            options={tiers.map((t) => [t, TIERS[t] ?? t])} />
          <Filter name="语言" value={route.lang} onChange={(lang) => go({ lang, item: "", q: "" })}
            options={[["en", "英文"], ["zh", "中文"]]} />
        </div>
        <dl className="help">
          {[["j k", "下一条 / 上一条"], ["Enter", "打开"], ["Esc", "返回列表"], ["e", "归档"], ["l", "稍后读"],
            ["m", "已读"], ["s", "收藏"], ["o", "打开原文"],
            ["h", "高亮选中的文字"], ["n", "高亮并写笔记"], ["a", "问 AI"], ["t", "中英对照"], ["/", "搜索"]].map(([k, name]) => (
            <div key={k}><dt>{k!.split(" ").map((x) => <kbd key={x}>{x}</kbd>)}</dt><dd>{name}</dd></div>
          ))}
        </dl>
      </aside>
      <main>
        <section className="list" inert={!!route.item} aria-label="文章列表">
          {!!marks.length && (
            <div className="marks">
              <h2>高亮和笔记</h2>
              {marks.map((m) => (
                <button key={m.id} onClick={() => go({ item: m.item_id, mark: m.id })}>
                  <q>{m.text}</q>{m.note && <span>{m.note}</span>}<span className="meta">{m.title}</span>
                </button>
              ))}
            </div>
          )}
          <ul>
            {items.map((i) => (
              <Row key={i.id} item={i} selected={i.id === current} onOpen={() => go({ item: i.id })} />
            ))}
          </ul>
          {error && <p className="empty">加载失败：{error}</p>}
          {!error && loading && !items.length && <p className="empty">加载中…</p>}
          {!error && !loading && !more && (
            <p className="empty">
              {items.length || marks.length ? "没有更多了" : route.q ? `没有找到“${route.q}”` : route.view === "inbox" ? "今天看完了" : "这里还没有文章"}
            </p>
          )}
        </section>
        {route.item && (
          <Reader id={route.item} mark={route.mark} listed={item} onAct={act} onClose={() => go({ item: "" })}
            onLeave={(id) => void settle(id)} onError={(text) => setToast({ text })} />
        )}
      </main>
      {importing && (
        <Import onClose={() => setImporting(false)} onDone={(added, status) => {
          setImporting(false);
          setToast({ text: `${status === "duplicate" ? "这篇已经有了" : status === "summary_only"
            ? "已导入，但只拿到摘要" : "已导入"}：${added.title}` });
          reload();
          refreshCounts();
          go({ view: status === "duplicate" ? route.view : "later", q: "", item: added.id });
        }} />
      )}
      <div className="toast" role="status">
        {toast && <div><span>{toast.text}</span>{toast.undo && <button onClick={toast.undo}>撤销</button>}</div>}
      </div>
    </div>
  );
}

function Row({ item, selected, onOpen }: { item: Hit; selected: boolean; onOpen: () => void }) {
  const row = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (selected) row.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  useImpression(item.id, row);
  return (
    <li ref={row} aria-current={selected || undefined}>
      <button onClick={onOpen}>
        <span className="title">{item.starred && <span className="star" aria-label="已收藏">★ </span>}{item.title}</span>
        <span className="meta">{details(item)}</span>
        {item.snippet
          ? <span className="blurb"><Snippet text={item.snippet} /></span>
          : item.summary && <span className="blurb">{item.summary}</span>}
      </button>
    </li>
  );
}

/** Matches are between \x02 and \x03. */
function Snippet({ text }: { text: string }) {
  return text.split("\x02").map((part, i) => {
    const [match, rest] = i ? part.split("\x03") : ["", part];
    return <span key={i}>{match && <mark>{match}</mark>}{rest}</span>;
  });
}

function SearchBox({ q, input, onSearch }: { q: string; input: RefObject<HTMLInputElement | null>; onSearch: (q: string) => void }) {
  const [text, setText] = useState(q);
  useEffect(() => setText((t) => (t.trim() === q ? t : q)), [q]);
  const typed = text.trim();
  const run = useRef(onSearch);
  run.current = onSearch;
  useEffect(() => {
    if (typed === q || document.activeElement !== input.current) return;
    const timer = setTimeout(() => run.current(typed), 250);
    return () => clearTimeout(timer);
  }, [typed, q, input]);
  return (
    <input ref={input} type="search" className="search" placeholder="搜索 /" aria-label="搜索" value={text}
      onChange={(e) => setText(e.target.value)}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Enter") {
          if (typed !== q) onSearch(typed);
          e.currentTarget.blur(); // so j and k move through the results
        } else if (e.key === "Escape") {
          setText("");
          if (q) onSearch("");
          e.currentTarget.blur();
        }
      }} />
  );
}

function Filter({ name, value, options, onChange }: {
  name: string; value: string; options: (readonly [string, string])[]; onChange: (v: string) => void;
}) {
  return (
    <label>
      {name}
      <select value={value} onChange={(e) => { onChange(e.target.value); e.target.blur(); }}>
        <option value="">全部</option>
        {options.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
      </select>
    </label>
  );
}

/** One view's items, page by page, or everything that matches `q`. */
function useItems(params: string, q: string) {
  const [items, setItems] = useState<Hit[]>([]);
  const [marks, setMarks] = useState<HighlightHit[]>([]);
  const [version, setVersion] = useState(0);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController>(undefined);

  const load = useCallback((from: string | null) => {
    const abort = (request.current = new AbortController());
    setLoading(true);
    setError("");
    const answer = q
      ? api.search(q, abort.signal).then((found) => ({ ...found, next_cursor: null }))
      : api.items(new URLSearchParams(`${params}${from ? `&cursor=${encodeURIComponent(from)}` : ""}`), abort.signal)
        .then((page) => ({ ...page, highlights: [] }));
    answer.then(
      (page) => {
        if (abort.signal.aborted) return;
        setMarks(page.highlights);
        setItems((old) => (from ? [...old, ...page.items.filter((p) => !old.some((o) => o.id === p.id))] : page.items));
        setCursor(page.next_cursor);
        setLoading(false);
      },
      (e: Error) => {
        if (abort.signal.aborted) return;
        setError(e.message);
        setLoading(false);
      });
  }, [params, q]);

  useEffect(() => {
    setItems([]);
    setMarks([]);
    setCursor(null);
    load(null);
    return () => request.current?.abort();
  }, [load, version]);

  const loadMore = useCallback(() => {
    if (cursor && !loading && !error) load(cursor);
  }, [cursor, loading, error, load]);
  const reload = useCallback(() => setVersion((v) => v + 1), []);
  return { items, setItems, marks, reload, more: cursor !== null, loadMore, loading, error };
}
