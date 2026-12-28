import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Chat, type Message, type NewHighlight } from "./api";

const COMMON = ["这段是什么意思？", "这里为什么这么说？", "举个具体的例子"];

/** Ask the model about a passage. Answers appear while they are written and are stored when complete. */
export function Ask({ item, parts, chat, enabled, onSaved, onDelete, onClose }: {
  item: string; parts: NewHighlight[]; chat: Chat | undefined; enabled: boolean;
  onSaved: (chat: Chat) => void; onDelete: (chat: Chat) => void; onClose: () => void;
}) {
  const [draft, setDraft] = useState("");
  const [asked, setAsked] = useState(""); // the question being answered
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const talk = useRef<HTMLDivElement>(null);
  const running = useRef<AbortController>(undefined);
  useEffect(() => () => running.current?.abort(), []);

  const messages: Message[] = chat?.messages ?? [];
  const send = async (question: string) => {
    question = question.trim();
    if (!question || asked || !enabled) return;
    const abort = (running.current = new AbortController());
    setAsked(question);
    setDraft("");
    setText("");
    setError("");
    try {
      const saved = chat
        ? await api.askMore(chat.id, question, setText, abort.signal)
        : await api.ask(item, parts, question, setText, abort.signal);
      if (!abort.signal.aborted) onSaved(saved);
    } catch (e) {
      if (abort.signal.aborted) return;
      setError((e as Error).message);
      setDraft(question); // to try again without typing it again
    }
    setAsked("");
  };

  // Bring a new question to the top; the answer then grows below it without moving what is being read.
  useEffect(() => {
    if (asked) talk.current?.querySelector(".question:last-of-type")?.scrollIntoView({ block: "start" });
  }, [asked]);

  return (
    <aside className="ask" aria-label="问 AI"
      onKeyDown={(e) => {
        if (e.key !== "Escape" || e.nativeEvent.isComposing) return;
        e.stopPropagation();
        e.nativeEvent.stopImmediatePropagation();
        onClose();
      }}>
      <header>
        <strong>问 AI</strong>
        <span className="gap" />
        {chat && !asked && <button onClick={() => onDelete(chat)}>删除</button>}
        <button onClick={onClose} title="Esc">关闭</button>
      </header>
      <div className="talk" ref={talk}>
        <q>{parts.map((p) => p.text).join(" … ")}</q>
        {messages.map((m, i) => (m.role === "user"
          ? <div key={i} className="question">{m.text}</div>
          : <Answer key={i} text={m.text} />))}
        {asked && <div className="question">{asked}</div>}
        {asked && (text ? <Answer text={text} /> : <p className="waiting" role="status">正在想…</p>)}
        {error && <p className="error" role="alert">{error}</p>}
      </div>
      <form onSubmit={(e) => { e.preventDefault(); void send(draft); }}>
        {!messages.length && !asked && (
          <div>{COMMON.map((q) => <button key={q} type="button" disabled={!enabled} onClick={() => void send(q)}>{q}</button>)}</div>
        )}
        <textarea autoFocus rows={2} value={draft} maxLength={4000} aria-label="问题"
          placeholder={messages.length ? "继续追问…" : "或者自己写一个问题…"}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
            e.preventDefault();
            void send(draft);
          }} />
        <div>
          <span className="gap" />
          <button className="primary" disabled={!!asked || !draft.trim() || !enabled}>提问</button>
        </div>
      </form>
    </aside>
  );
}

/** The little formatting we ask the model for. Text only ever becomes text, never HTML. */
function Answer({ text }: { text: string }) {
  return (
    <div className="answer">
      {text.split(/^```.*$/m).map((block, i) => (i % 2
        ? <pre key={i}>{block.trim()}</pre>
        : block.split(/\n{2,}/).filter((p) => p.trim()).map((p, j) => <p key={`${i}.${j}`}>{inline(p.trim())}</p>)))}
    </div>
  );
}

const inline = (text: string): ReactNode[] =>
  text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((s, i) =>
    i % 2 === 0 ? s : s.startsWith("`") ? <code key={i}>{s.slice(1, -1)}</code> : <strong key={i}>{s.slice(2, -2)}</strong>);
