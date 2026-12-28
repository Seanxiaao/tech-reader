import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { fromRange, paint } from "./anchor";
import { Ask } from "./Ask";
import { api, type Action, type Article, type Chat, type Highlight, type Item, type NewHighlight } from "./api";
import { showChinese, type Translations } from "./bilingual";
import { dress } from "./content";
import { log, useReading } from "./events";
import { date } from "./format";
import { useKeys } from "./keys";
import { useSpot } from "./place";

const SIZES = [16, 17, 18, 19, 20, 22, 24];

interface Props {
  id: string;
  /** Highlight to scroll to, from a search result. */
  mark: string;
  /** The list's copy, which has the current state and star. */
  listed: Item | undefined;
  onAct: (item: Item, action: Action) => void;
  onClose: () => void;
  /** The article was left and its reading events are stored. */
  onLeave: (id: string) => void;
  onError: (message: string) => void;
}

/** Where a popup goes, relative to the scrolled content of the pane. */
interface Spot { top: number; left: number }

export function Reader({ id, mark, listed, onAct, onClose, onLeave, onError }: Props) {
  const [article, setArticle] = useState<Article>();
  const [error, setError] = useState("");
  const [size, setSize] = useState(() => Number(localStorage.getItem("size")) || 18);
  const [picked, setPicked] = useState<{ parts: NewHighlight[]; spot: Spot }>();
  const [editing, setEditing] = useState<{ id: string; spot: Spot }>();
  const [canAsk, setCanAsk] = useState(false);
  /** The open conversation; without `chat` it has not started. `key` keeps the panel when it does. */
  const [asking, setAsking] = useState<{ key: number; parts: NewHighlight[]; chat?: Chat }>();
  const [bilingual, setBilingual] = useState(() => localStorage.getItem("bilingual") === "1");
  const [translating, setTranslating] = useState(false);
  const pane = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const ready = article?.id === id;
  const highlights = ready ? article.highlights : undefined;

  useEffect(() => {
    const abort = new AbortController();
    setError("");
    setPicked(undefined);
    setEditing(undefined);
    setAsking(undefined);
    api.item(id, abort.signal).then(setArticle, (e: Error) => {
      if (!abort.signal.aborted) setError(e.message);
    });
    return () => abort.abort();
  }, [id]);

  useLayoutEffect(() => {
    if (!ready) return;
    pane.current?.scrollTo(0, 0);
    pane.current?.focus(); // so space and arrow keys scroll the article
  }, [ready, id]);
  useSpot(id, ready, !!mark, pane); // after the scroll to the top above
  useEffect(() => {
    api.canAsk().then((a) => setCanAsk(a.ready), () => setCanAsk(false));
  }, []);
  const title = ready ? article.title : "";
  useEffect(() => {
    if (!title) return;
    const before = document.title;
    document.title = title;
    return () => void (document.title = before);
  }, [title]);
  useReading(id, ready, pane, onLeave);

  // ---------- highlights ----------

  const spotBelow = useCallback((box: DOMRect, width: number): Spot => {
    const p = pane.current!.getBoundingClientRect();
    const left = Math.max(8, Math.min(box.left - p.left, p.width - width - 24));
    return { top: box.bottom - p.top + pane.current!.scrollTop + 8, left };
  }, []);
  const setHighlights = (change: (old: Highlight[]) => Highlight[]) =>
    setArticle((a) => (a?.id === id ? { ...a, highlights: change(a.highlights) } : a));

  const edit = useCallback((highlight: string, scroll = false) => {
    const marks = content.current?.querySelectorAll(`[data-highlight="${CSS.escape(highlight)}"]`);
    const last = marks?.[marks.length - 1];
    if (!last) return;
    if (scroll) marks[0]!.scrollIntoView({ block: "center" });
    setEditing({ id: highlight, spot: spotBelow(last.getBoundingClientRect(), 340) });
  }, [spotBelow]);

  const locate = useCallback((highlight: string) => {
    content.current?.querySelector(`[data-highlight="${CSS.escape(highlight)}"]`)?.scrollIntoView({ block: "center" });
  }, []);
  useEffect(() => {
    if (ready && mark) locate(mark);
  }, [ready, mark, locate]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const changed = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const sel = getSelection();
        const range = sel && !sel.isCollapsed && sel.rangeCount ? sel.getRangeAt(0) : undefined;
        const parts = range && content.current?.contains(sel!.anchorNode) ? fromRange(content.current, range) : [];
        const boxes = range?.getClientRects();
        setPicked(parts.length && boxes?.length ? { parts, spot: spotBelow(boxes[boxes.length - 1]!, 170) } : undefined);
      }, 120);
    };
    document.addEventListener("selectionchange", changed);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("selectionchange", changed);
    };
  }, [spotBelow]);

  /** What is selected right now (`picked` is a moment behind it), and unselect it. */
  const take = (): NewHighlight[] => {
    const sel = getSelection();
    if (!sel || sel.isCollapsed || !content.current?.contains(sel.anchorNode)) return [];
    const parts = fromRange(content.current, sel.getRangeAt(0));
    if (parts.length) {
      sel.removeAllRanges();
      setPicked(undefined);
    }
    return parts;
  };
  const save = async (withNote: boolean) => {
    const parts = take();
    if (!parts.length) return;
    const known = highlights?.find((h) => h.paragraph_id === parts[0]!.paragraph_id
      && h.start === parts[0]!.start && h.end === parts[0]!.end);
    if (known && parts.length === 1) return edit(known.id);
    try {
      const added: Highlight[] = [];
      for (const p of parts) added.push(await api.highlight(id, p));
      setHighlights((old) => [...old, ...added]);
      if (withNote) opening.current = added[0]!.id;
    } catch (e) {
      onError(`高亮没有保存：${(e as Error).message}`);
    }
  };
  const opening = useRef(""); // its <mark> exists only after the next paint
  useEffect(() => {
    if (!opening.current) return;
    edit(opening.current);
    opening.current = "";
  }, [highlights, edit]);

  const closeEditor = () => {
    setEditing(undefined);
    pane.current?.focus({ preventScroll: true });
  };
  const saveNote = async (h: Highlight, note: string) => {
    if (note.trim() !== (h.note ?? "")) {
      try {
        const saved = await api.editNote(h.id, note);
        setHighlights((old) => old.map((o) => (o.id === h.id ? saved : o)));
      } catch (e) {
        return onError(`笔记没有保存：${(e as Error).message}`); // the editor stays open with the text
      }
    }
    closeEditor();
  };
  const remove = async (h: Highlight) => {
    try {
      await api.deleteHighlight(h.id);
      setHighlights((old) => old.filter((o) => o.id !== h.id));
      closeEditor();
    } catch (e) {
      onError(`没有删除：${(e as Error).message}`);
    }
  };

  // ---------- Chinese ----------

  const missing = ready ? article.untranslated : 0;
  const translatable = ready && (Object.keys(article.translations).length > 0 || (canAsk && missing > 0));
  const wanted = ready && bilingual && canAsk && missing > 0;
  const report = useRef(onError);
  report.current = onError;
  useEffect(() => {
    if (!wanted) return;
    const abort = new AbortController(); // leaving the article stops the work; what is done is stored
    const change = (f: (a: Article) => Article) => {
      if (!abort.signal.aborted) setArticle((a) => (a?.id === id ? f(a) : a));
    };
    setTranslating(true);
    api.translate(id, (pid, html) => change((a) => ({ ...a, translations: { ...a.translations, [pid]: html } })), abort.signal)
      .then((untranslated) => change((a) => ({ ...a, untranslated })), (e: Error) => {
        if (abort.signal.aborted) return;
        report.current(`翻译没有完成：${e.message}`);
        setBilingual(false); // switching it on again tries again
      })
      .finally(() => !abort.signal.aborted && setTranslating(false));
    return () => {
      abort.abort();
      setTranslating(false);
    };
  }, [id, wanted]);
  const switchBilingual = () => {
    if (!translatable) return;
    localStorage.setItem("bilingual", bilingual ? "0" : "1");
    setBilingual(!bilingual);
  };

  // ---------- questions ----------

  const chats = ready ? article.chats : [];
  const openAsk = (parts: NewHighlight[], chat?: Chat) => {
    setEditing(undefined);
    setAsking({ key: Date.now(), parts, chat });
  };
  const ask = () => {
    const parts = canAsk ? take() : [];
    if (parts.length) openAsk(parts);
  };
  const closeAsk = () => {
    setAsking(undefined);
    pane.current?.focus({ preventScroll: true });
  };
  const keepChat = (chat: Chat) => {
    setArticle((a) => (a?.id === chat.item_id
      ? { ...a, chats: a.chats.some((c) => c.id === chat.id) ? a.chats.map((c) => (c.id === chat.id ? chat : c)) : [...a.chats, chat] } : a));
    setAsking((now) => now && { ...now, chat });
  };
  const deleteChat = async (chat: Chat) => {
    try {
      await api.deleteChat(chat.id);
      setArticle((a) => (a?.id === chat.item_id ? { ...a, chats: a.chats.filter((c) => c.id !== chat.id) } : a));
      closeAsk();
    } catch (e) {
      onError(`没有删除：${(e as Error).message}`);
    }
  };

  useKeys({ h: () => void save(false), n: () => void save(true), a: ask, t: switchBilingual });

  // ---------- page ----------

  const resize = (step: number) => {
    const next = SIZES[SIZES.indexOf(size) + step];
    if (!next) return;
    localStorage.setItem("size", String(next));
    setSize(next);
    setEditing(undefined);
  };
  const item: Item | undefined = listed ?? (ready ? article : undefined);
  const button = (action: Action, name: string, key: string) =>
    item && <button onClick={() => onAct(item, action)} title={`${name} (${key})`}>{name}</button>;
  const original = (className?: string) => (
    <a className={className} href={article!.url} target="_blank" rel="noopener noreferrer"
      onClick={() => log(id, "open_original")}>打开原文</a>
  );
  const edited = editing && highlights?.find((h) => h.id === editing.id);

  return (
    <section className={asking ? "reader asking" : "reader"} ref={pane} tabIndex={-1} aria-label="阅读">
      <nav className="tools">
        <button onClick={onClose} title="返回列表 (Esc)">← 返回</button>
        <span className="gap" />
        {item?.state === "archived" ? button("inbox", "移回收件箱", "e") : button("archive", "归档", "e")}
        {item?.state === "later" ? button("inbox", "移回收件箱", "l") : button("later", "稍后读", "l")}
        {item && item.state !== "read" && button("mark-read", "标为已读", "m")}
        {item?.starred ? button("unstar", "★ 已收藏", "s") : button("star", "☆ 收藏", "s")}
        {translatable && (
          <button onClick={switchBilingual} aria-pressed={bilingual} title="中英对照 (t)">
            {translating ? "翻译中…" : bilingual ? "只看英文" : "中英对照"}
          </button>
        )}
        <span className="sizes">
          <button onClick={() => resize(-1)} disabled={size === SIZES[0]} aria-label="缩小文字">A−</button>
          <button onClick={() => resize(1)} disabled={size === SIZES.at(-1)} aria-label="放大文字">A+</button>
        </span>
      </nav>
      {error && <p className="empty">打不开这篇文章：{error}</p>}
      {ready && !error && (
        <div className={highlights?.length || chats.length ? "page noted" : "page"}>
          <article style={{ fontSize: size }} lang={article.lang ?? undefined}>
            <header>
              <h1>{article.title}</h1>
              <p className="meta">
                {[article.source.name, article.author, date(article.published_at),
                  article.minutes && `${article.minutes} 分钟`].filter(Boolean).join(" · ")}
                {" · "}
                {original()}
              </p>
            </header>
            {article.content_html
              ? <Content html={article.content_html} title={article.title} highlights={article.highlights}
                  chinese={bilingual ? article.translations : undefined}
                  root={content} onMark={edit} />
              : <div className="summary">
                  <p>{article.summary ?? "这篇文章没有摘要。"}</p>
                  {original("primary")}
                </div>}
          </article>
          {!!(highlights?.length || chats.length) && (
            <aside className="notes" aria-label="高亮和笔记">
              {!!chats.length && <h2>问答 {chats.length}</h2>}
              {chats.map((c) => (
                <button key={c.id} onClick={() => openAsk(c.parts, c)}>
                  <q>{c.parts.map((p) => p.text).join(" … ")}</q>
                  <span>{c.messages[0]?.text}</span>
                </button>
              ))}
              {!!highlights?.length && <h2>高亮 {highlights.length}</h2>}
              {inOrder(highlights ?? []).map((h) => (
                <button key={h.id} onClick={() => edit(h.id, true)}>
                  <q>{h.text}</q>
                  {h.note && <span>{h.note}</span>}
                </button>
              ))}
            </aside>
          )}
        </div>
      )}
      {picked && !editing && (
        <div className="popup pick" style={picked.spot} onMouseDown={(e) => e.preventDefault() /* keep the selection */}>
          <button onClick={() => void save(false)}>高亮 <kbd>h</kbd></button>
          <button onClick={() => void save(true)}>写笔记 <kbd>n</kbd></button>
          {canAsk && <button onClick={ask}>问 AI <kbd>a</kbd></button>}
        </div>
      )}
      {asking && (
        <Ask key={asking.key} item={id} parts={asking.parts} chat={asking.chat} enabled={canAsk}
          onSaved={keepChat} onDelete={(c) => void deleteChat(c)} onClose={closeAsk} />
      )}
      {edited && (
        <NoteEditor key={edited.id} highlight={edited} spot={editing.spot} onClose={closeEditor}
          onSave={(note) => void saveNote(edited, note)} onDelete={() => void remove(edited)} />
      )}
    </section>
  );
}

const order = (h: Highlight) => Number(/^p(\d+)-/.exec(h.paragraph_id)?.[1] ?? 0);
const inOrder = (all: Highlight[]) => all.toSorted((a, b) => order(a) - order(b) || a.start - b.start);

function NoteEditor({ highlight, spot, onSave, onDelete, onClose }: {
  highlight: Highlight; spot: Spot; onSave: (note: string) => void; onDelete: () => void; onClose: () => void;
}) {
  const [note, setNote] = useState(highlight.note ?? "");
  return (
    <form className="popup note" style={spot} onSubmit={(e) => { e.preventDefault(); onSave(note); }}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Escape") {
          e.stopPropagation();
          e.nativeEvent.stopImmediatePropagation();
          onClose();
        } else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) onSave(note);
      }}>
      <textarea autoFocus rows={4} value={note} placeholder="写点笔记…" aria-label="笔记"
        onChange={(e) => setNote(e.target.value)} />
      <div>
        <button type="button" onClick={onDelete}>删除高亮</button>
        <span className="gap" />
        <button type="button" onClick={onClose}>取消</button>
        <button className="primary" title="Cmd / Ctrl + Enter">保存</button>
      </div>
    </form>
  );
}

/** The server cleans this HTML. Memoized: a re-render must not undo what `dress` and `paint` did. */
const Content = memo(function Content({ html, title, highlights, chinese, root, onMark }: {
  html: string; title: string; highlights: Highlight[]; chinese: Translations | undefined; root: RefObject<HTMLDivElement | null>; onMark: (id: string) => void;
}) {
  useLayoutEffect(() => {
    if (!root.current) return;
    root.current.innerHTML = html;
    dress(root.current, title);
  }, [html, title, root]);
  useLayoutEffect(() => {
    if (root.current) paint(root.current, highlights);
  }, [html, title, highlights, root]);

  useLayoutEffect(() => {
    if (root.current) showChinese(root.current, chinese);
  }, [html, title, chinese, root]);

  const open = (target: EventTarget) => {
    const el = target as HTMLElement;
    const id = el.closest<HTMLElement>("[data-highlight]")?.dataset.highlight;
    if (id && !el.closest("a") && getSelection()?.isCollapsed !== false) onMark(id);
  };
  return (
    <div className="content" ref={root} onClick={(e) => open(e.target)}
      onKeyDown={(e) => { if (e.key === "Enter") open(e.target); }} />
  );
});
