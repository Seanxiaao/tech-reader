import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Action, type Counts, type Item, type Source, type State } from "./api";
import { details, TIERS } from "./format";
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

const belongs = (item: Item, view: View) => (view === "starred" ? item.starred : item.state === view);

export function App() {
  const [route, go] = useRoute();
  const { items, setItems, more, loadMore, loading, error } = useItems(listParams(route).toString());
  const [selected, setSelected] = useState("");
  const [counts, setCounts] = useState<Counts>();
  const [sources, setSources] = useState<Source[]>([]);
  const [toast, setToast] = useState<Toast>();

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

  const act = async (target: Item, action: Action) => {
    const index = items.findIndex((i) => i.id === target.id);
    try {
      const updated = await api.act(target.id, action);
      refreshCounts();
      if (index >= 0 && !belongs(updated, route.view)) {
        const next = items[index + 1] ?? items[index - 1];
        setItems((all) => all.filter((i) => i.id !== target.id));
        if (current === target.id) {
          if (next) show(next);
          else if (route.item) go({ item: "" }, true);
        }
      } else {
        setItems((all) => all.map((i) => (i.id === target.id ? updated : i)));
      }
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
    Escape: route.item ? () => go({ item: "" }) : undefined,
    e: press("archive", "inbox", (i) => i.state === "archived"),
    l: press("later", "inbox", (i) => i.state === "later"),
    m: press("mark-read", "inbox", (i) => i.state === "read"),
    s: press("star", "unstar", (i) => i.starred),
    o: () => item && window.open(item.url, "_blank", "noopener,noreferrer"),
  });

  const tiers = [...new Set(sources.map((s) => s.tier))];
  return (
    <div className="app">
      <aside>
        <nav>
          {VIEWS.map((v) => (
            <button key={v.id} aria-current={route.view === v.id || undefined}
              onClick={() => go({ view: v.id, item: "" })}>
              {v.name}<span className="count">{counts?.[v.id] || ""}</span>
            </button>
          ))}
        </nav>
        <div className="filters">
          <Filter name="来源" value={route.source} onChange={(source) => go({ source, item: "" })}
            options={sources.map((s) => [s.slug, s.name])} />
          <Filter name="层级" value={route.tier} onChange={(tier) => go({ tier, item: "" })}
            options={tiers.map((t) => [t, TIERS[t] ?? t])} />
          <Filter name="语言" value={route.lang} onChange={(lang) => go({ lang, item: "" })}
            options={[["en", "英文"], ["zh", "中文"]]} />
        </div>
        <dl className="help">
          {[["j k", "下一条 / 上一条"], ["Enter", "打开"], ["Esc", "返回列表"], ["e", "归档"], ["l", "稍后读"],
            ["m", "已读"], ["s", "收藏"], ["o", "打开原文"]].map(([k, name]) => (
            <div key={k}><dt>{k!.split(" ").map((x) => <kbd key={x}>{x}</kbd>)}</dt><dd>{name}</dd></div>
          ))}
        </dl>
      </aside>
      <main>
        <section className="list" inert={!!route.item} aria-label="文章列表">
          <ul>
            {items.map((i) => (
              <Row key={i.id} item={i} selected={i.id === current} onOpen={() => go({ item: i.id })} />
            ))}
          </ul>
          {error && <p className="empty">加载失败：{error}</p>}
          {!error && loading && !items.length && <p className="empty">加载中…</p>}
          {!error && !loading && !more && (
            <p className="empty">
              {items.length ? "没有更多了" : route.view === "inbox" ? "今天看完了" : "这里还没有文章"}
            </p>
          )}
        </section>
        {route.item && <Reader id={route.item} listed={item} onAct={act} onClose={() => go({ item: "" })} />}
      </main>
      <div className="toast" role="status">
        {toast && <div><span>{toast.text}</span>{toast.undo && <button onClick={toast.undo}>撤销</button>}</div>}
      </div>
    </div>
  );
}

function Row({ item, selected, onOpen }: { item: Item; selected: boolean; onOpen: () => void }) {
  const row = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (selected) row.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  return (
    <li ref={row} aria-current={selected || undefined}>
      <button onClick={onOpen}>
        <span className="title">{item.starred && <span className="star" aria-label="已收藏">★ </span>}{item.title}</span>
        <span className="meta">{details(item)}</span>
        {item.summary && <span className="blurb">{item.summary}</span>}
      </button>
    </li>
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

/** One view's items, page by page. */
function useItems(params: string) {
  const [items, setItems] = useState<Item[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const request = useRef<AbortController>(undefined);

  const load = useCallback((from: string | null) => {
    const abort = (request.current = new AbortController());
    setLoading(true);
    setError("");
    api.items(new URLSearchParams(`${params}${from ? `&cursor=${encodeURIComponent(from)}` : ""}`), abort.signal).then(
      (page) => {
        if (abort.signal.aborted) return;
        setItems((old) => (from ? [...old, ...page.items.filter((p) => !old.some((o) => o.id === p.id))] : page.items));
        setCursor(page.next_cursor);
        setLoading(false);
      },
      (e: Error) => {
        if (abort.signal.aborted) return;
        setError(e.message);
        setLoading(false);
      });
  }, [params]);

  useEffect(() => {
    setItems([]);
    setCursor(null);
    load(null);
    return () => request.current?.abort();
  }, [load]);

  const loadMore = useCallback(() => {
    if (cursor && !loading && !error) load(cursor);
  }, [cursor, loading, error, load]);
  return { items, setItems, more: cursor !== null, loadMore, loading, error };
}
