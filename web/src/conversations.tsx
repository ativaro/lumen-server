import { tr, locale } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { api, states, Task } from "./api";

export { Answer } from "./answer";
import { Answer } from "./answer";

export function ConversationHistory({ task }: { task: Task }) {
  const [rows, setRows] = useState<Task[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setRows([]);
    setError("");
    if (task.parent_id || task.rerun_of)
      api<Task[]>("/tasks/" + task.id + "/history")
        .then((r) => {
          if (active) setRows(r.filter((t) => t.id !== task.id));
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [task.id]);
  return (
    <>
      {error && <p role="alert">{error}</p>}
      {rows.map((row) => (
        <div className="conversation-turn" key={row.id}>
          <div className="user-message">{row.prompt}</div>
          <Answer text={row.result || ""} />
        </div>
      ))}
    </>
  );
}
export function RecentConversations({ workspace, open, selectedId, selectedConversationId }: {
  workspace: string;
  open: (task: Task) => void;
  selectedId?: string;
  selectedConversationId?: string;
}) {
  const [rows, setRows] = useState<Task[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [pages, setPages] = useState(1);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    return () => request.current?.abort();
  }, [workspace]);
  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    async function load() {
      if (loading) return;
      loading = true;
      try {
        const loaded: Task[] = [];
        let cursor: string | null = null;
        for (let page = 0; page < pages; page++) {
          const r: { items: Task[]; next: string | null } = await api("/conversations?workspace=" + encodeURIComponent(workspace) +
            (cursor ? "&before=" + encodeURIComponent(cursor) : ""), undefined, undefined, controller.signal);
          loaded.push(...r.items.filter((t: Task) => !loaded.some(o => o.conversation_id === t.conversation_id)));
          cursor = r.next;
          if (!cursor) break;
        }
        if (!controller.signal.aborted) { setRows(loaded); setNext(cursor); setError(""); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { loading = false; if (!controller.signal.aborted) setBusy(false); }
    }
    load();
    const timer = setInterval(load, 4000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [workspace, pages, selectedId]);
  return <section className="recent-conversations" aria-label={tr("Letzte Gespräche")} aria-busy={busy}>
    <h3>{tr("Letzte Gespräche")}</h3>
    {!rows.length && !error && <p className="muted" role="status">{tr(busy ? "Gespräche werden geladen …" : "Deine Gespräche erscheinen hier.")}</p>}
    {rows.map(row => <button className="list-row" key={row.conversation_id} disabled={busy}
      aria-current={row.conversation_id === selectedConversationId ? "true" : undefined}
      onClick={async () => {
        if (busy) return;
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setBusy(true); setError("");
        try {
          const task = await api<Task>("/conversations/" + row.conversation_id, undefined, undefined, controller.signal);
          if (!controller.signal.aborted) open(task);
        } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
        finally { if (!controller.signal.aborted) setBusy(false); }
      }}>
      <span><strong>{row.title}</strong><small>
        <time dateTime={row.created}>{new Date(row.created).toLocaleString(locale(), { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</time>
        {" · "}{tr(states[row.state] ?? row.state)}
      </small></span>
    </button>)}
    {next && <button disabled={busy} onClick={() => { setBusy(true); setPages(n => n + 1); }}>{tr("Mehr laden")}</button>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
