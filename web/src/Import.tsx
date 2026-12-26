import { useEffect, useRef, useState } from "react";
import { api, type Item } from "./api";

/** What was typed, as an import request. Addresses may lack https://. */
function target(text: string): { url: string } | { arxiv_id: string } | undefined {
  if (/^(arxiv:\s*)?\d{4}\.\d{4,5}(v\d+)?$/i.test(text)) return { arxiv_id: text };
  if (/^https?:\/\/\S+$/i.test(text)) return { url: text };
  if (/^[\w-]+(\.[\w-]+)+(\/\S*)?$/.test(text)) return { url: `https://${text}` };
  return undefined;
}

export function Import({ onClose, onDone }: { onClose: () => void; onDone: (item: Item, status: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const what = target(text.trim());
  const gone = useRef(false);

  useEffect(() => {
    gone.current = false;
    dialog.current?.showModal();
    return () => void (gone.current = true);
  }, []);

  const submit = async () => {
    if (!what) return setError("请输入网址，或者 arXiv ID（例如 2305.20050）");
    setBusy(true);
    setError("");
    try {
      const { item, status } = await api.import(what);
      if (!gone.current) onDone(item, status);
    } catch (e) {
      setError(`导入失败：${(e as Error).message}`);
      setBusy(false);
    }
  };
  const arxiv = what && ("arxiv_id" in what || /arxiv\.org/i.test(what.url));

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="import-title">
      <form onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <h2 id="import-title">导入文章</h2>
        <input autoFocus value={text} onChange={(e) => setText(e.target.value)} disabled={busy}
          placeholder="网址或 arXiv ID" aria-label="网址或 arXiv ID" spellCheck={false} />
        <p className={error ? "error" : ""} role="status">
          {error || (busy ? `正在抓取…${arxiv ? " arXiv 要求放慢访问，大约需要 30 秒" : ""}` : "导入后放在“稍后读”")}
        </p>
        <div>
          <span className="gap" />
          <button type="button" onClick={() => dialog.current?.close()}>{busy ? "关闭（继续在后台导入）" : "取消"}</button>
          <button className="primary" disabled={busy}>导入</button>
        </div>
      </form>
    </dialog>
  );
}
