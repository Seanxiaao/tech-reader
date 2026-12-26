import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type Action, type Article, type Item } from "./api";
import { dress } from "./content";
import { date } from "./format";

const SIZES = [16, 17, 18, 19, 20, 22, 24];

interface Props {
  id: string;
  /** The list's copy, which has the current state and star. */
  listed: Item | undefined;
  onAct: (item: Item, action: Action) => void;
  onClose: () => void;
}

export function Reader({ id, listed, onAct, onClose }: Props) {
  const [article, setArticle] = useState<Article>();
  const [error, setError] = useState("");
  const [size, setSize] = useState(() => Number(localStorage.getItem("size")) || 18);
  const pane = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const abort = new AbortController();
    setError("");
    api.item(id, abort.signal).then(setArticle, (e: Error) => {
      if (!abort.signal.aborted) setError(e.message);
    });
    return () => abort.abort();
  }, [id]);

  const ready = article?.id === id;
  useLayoutEffect(() => {
    if (!ready) return;
    pane.current?.scrollTo(0, 0);
    pane.current?.focus(); // so space and arrow keys scroll the article
    const before = document.title;
    document.title = article.title;
    return () => void (document.title = before);
  }, [ready, article]);

  const resize = (step: number) => {
    const next = SIZES[SIZES.indexOf(size) + step];
    if (!next) return;
    localStorage.setItem("size", String(next));
    setSize(next);
  };

  const item: Item | undefined = listed ?? (ready ? article : undefined);
  const button = (action: Action, name: string, key: string) =>
    item && <button onClick={() => onAct(item, action)} title={`${name} (${key})`}>{name}</button>;

  return (
    <section className="reader" ref={pane} tabIndex={-1} aria-label="阅读">
      <nav className="tools">
        <button onClick={onClose} title="返回列表 (Esc)">← 返回</button>
        <span className="gap" />
        {item?.state === "archived" ? button("inbox", "移回收件箱", "e") : button("archive", "归档", "e")}
        {item?.state === "later" ? button("inbox", "移回收件箱", "l") : button("later", "稍后读", "l")}
        {item && item.state !== "read" && button("mark-read", "标为已读", "m")}
        {item?.starred ? button("unstar", "★ 已收藏", "s") : button("star", "☆ 收藏", "s")}
        <span className="sizes">
          <button onClick={() => resize(-1)} disabled={size === SIZES[0]} aria-label="缩小文字">A−</button>
          <button onClick={() => resize(1)} disabled={size === SIZES.at(-1)} aria-label="放大文字">A+</button>
        </span>
      </nav>
      {error && <p className="empty">打不开这篇文章：{error}</p>}
      {ready && !error && (
        <article style={{ fontSize: size }} lang={article.lang ?? undefined}>
          <header>
            <h1>{article.title}</h1>
            <p className="meta">
              {[article.source.name, article.author, date(article.published_at),
                article.minutes && `${article.minutes} 分钟`].filter(Boolean).join(" · ")}
              {" · "}
              <a href={article.url} target="_blank" rel="noopener noreferrer">打开原文</a>
            </p>
          </header>
          {article.content_html
            ? <Content html={article.content_html} title={article.title} />
            : <div className="summary">
                <p>{article.summary ?? "这篇文章没有摘要。"}</p>
                <a className="primary" href={article.url} target="_blank" rel="noopener noreferrer">打开原文</a>
              </div>}
        </article>
      )}
    </section>
  );
}

/** The server cleans this HTML. Memoized: a re-render must not undo what `dress` did. */
const Content = memo(function Content({ html, title }: { html: string; title: string }) {
  const root = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!root.current) return;
    root.current.innerHTML = html;
    dress(root.current, title);
  }, [html, title]);
  return <div className="content" ref={root} />;
});
