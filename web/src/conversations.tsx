import { tr, locale, order } from "./i18n";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { LumenHalo } from "./lumen-halo";
import { api, isWoken, stateLabel, waitsForPart, type Said, Task } from "./api";
import { gone, lastRead } from "./read-requests";

export { Answer } from "./answer";
import { Answer } from "./answer";

export function WakeStatus({ created }: { created?: string | number }) {
  const date = created == null ? null : new Date(created);
  return <p className="muted" role="status">
    <span>{tr("Automatisch fortgesetzt")}</span>
    {date && !Number.isNaN(date.getTime()) && <> <time dateTime={date.toISOString()} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</time></>}
  </p>;
}

export function ConversationMessages({ task, children, result, resend }: { task: Task; children?: ReactNode; result?:ReactNode; resend?: (said: Said) => Promise<void> }) {
  const [copied, setCopied] = useState(false), [error, setError] = useState("");
  useEffect(() => { setCopied(false); setError(""); }, [task.id, task.result]);
  const active = !["completed", "failed", "cancelled", "interrupted"].includes(task.state);
  const date = task.created && new Date(task.created);
  const time = date && !Number.isNaN(date.getTime()) ? <time dateTime={task.created} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</time> : null;
  return <>
    {isWoken(task) ? <WakeStatus created={task.created}/> : <div className="conversation-message-row conversation-message-row--user">
      <div className="conversation-message conversation-message--user user-message">{order(task.prompt)}</div>
      {time}
    </div>}
    <SaidMessages task={task} resend={resend}/>
    <div className="conversation-message-row conversation-message-row--assistant">
      <div className="conversation-speaker"><LumenHalo active={active && task.state !== "waiting_approval"}/><strong>Lumen</strong>{time}</div>
      <div className="conversation-message conversation-message--assistant">
        {!!task.outcomes?.length && <ol className="conversation-outcomes">
          {task.outcomes.map(row => <li key={row.id}>
            <strong>{row.title}</strong><p className="words">{row.body}</p>
          </li>)}
        </ol>}
        {result??(task.result ? <Answer text={task.result}/> : <p className="muted" role="status">{tr(active && task.state !== "waiting_approval" ? "Antwort wird vorbereitet …" : stateLabel(task))}</p>)}
        {task.error && <p className="error" role="alert">{tr(task.error)}</p>}
        <ProviderNote task={task}/>
      </div>
      {task.result && task.state !== "completed" && <small className="conversation-response-state" role="status">{tr(stateLabel(task))}</small>}
      {(task.result || children) && <div className="conversation-actions">
        {task.result && <button aria-label={tr(copied ? "Kopiert" : "Antwort kopieren")} title={tr(copied ? "Kopiert" : "Antwort kopieren")} onClick={async () => {
          try { await navigator.clipboard.writeText(task.result!); setCopied(true); setError(""); }
          catch { setError(tr("Die Antwort konnte nicht in die Zwischenablage kopiert werden.")); }
        }}>{copied ? <Check size={15}/> : <Copy size={15}/>}</button>}
        {children}
      </div>}
      {error && <p className="error" role="alert">{error}</p>}
    </div>
  </>;
}

/** What the person wrote while the run worked, and whether Lumen read it. */
function SaidMessages({ task, resend }: { task: Task; resend?: (said: Said) => Promise<void> }) {
  const [sending, setSending] = useState("");
  const over = ["completed", "failed", "cancelled", "interrupted"].includes(task.state);
  return <>{task.said?.map(said => <div className="conversation-message-row conversation-message-row--user" key={said.key}>
    <div className="conversation-message conversation-message--user user-message">{said.text}</div>
    <div className="conversation-said-state">
      <span role="status">{tr(said.read ? "gelesen" : over ? "nicht mehr gelesen"
        : task.state === "waiting_approval" && !waitsForPart(task) ? "Lumen liest das nach deiner Entscheidung"
        : "Lumen liest das beim nächsten Schritt")}</span>
      {!said.read && over && resend && <button className="secondary" disabled={sending === said.key} onClick={async () => {
        setSending(said.key);
        try { await resend(said); } finally { setSending(""); }
      }}>{tr("Senden")}</button>}
    </div>
  </div>)}</>;
}

/** What a limit of the model provider means for the run: Lumen waits for the next attempt, or
 * the refusal stands. The provider's own words only as plain text, marked as theirs. */
export function ProviderNote({ task }: { task: Task }) {
  const note = task.engine_trace?.provider;
  const active = !["completed", "failed", "cancelled", "interrupted"].includes(task.state);
  if (!note || note.state === "waiting" && !active) return null;
  const until = note.until ? new Date(note.until) : null;
  const known = until && !Number.isNaN(until.getTime());
  const time = known ? until.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  const day = known ? until.toDateString() === new Date().toDateString() ? until.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })
    : until.toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "";
  return <div className="provider-note" role="status">
    {note.state === "waiting" ? <p>{tr("Der Modellanbieter lehnt gerade ab. Lumen wartet und versucht es noch einmal um")} {time}.</p>
      : day && <p>{tr("Laut Modellanbieter frühestens wieder ab")} {day}.</p>}
    {note.quote && <p className="muted">{tr("Der Modellanbieter schreibt:")} „{note.quote}“</p>}
    <a href="/?app=settings&section=provider#tokenverbrauch">{tr("Tokenverbrauch ansehen")}</a>
  </div>;
}

export const historyPath = (id: string) => "/tasks/" + id + "/history";
export function ConversationHistory({ task, dialog = false }: { task: Task; dialog?: boolean }) {
  const earlier = (all?: Task[]) => (task.parent_id || task.rerun_of) && all ? all.filter((t) => t.id !== task.id) : [];
  const [rows, setRows] = useState<Task[]>(() => earlier(lastRead(historyPath(task.id))));
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setRows(earlier(lastRead(historyPath(task.id))));
    setError("");
    if (task.parent_id || task.rerun_of)
      api<Task[]>(historyPath(task.id))
        .then((r) => {
          if (active) setRows(earlier(r));
        })
        .catch((e) => {
          if (!active) return;
          if (gone(e)) setRows([]);
          setError(e.message);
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
          {dialog ? <ConversationMessages task={row}/> : <>{isWoken(row) ? <WakeStatus created={row.created}/> : <div className="user-message">{order(row.prompt)}</div>}<SaidMessages task={row}/><Answer text={row.result || ""}/></>}
        </div>
      ))}
    </>
  );
}
export function RecentConversations({ open, selectedId, selectedConversationId, remove }: {
  open: (task: Task) => void;
  remove: (task: Task) => void;
  selectedId?: string;
  selectedConversationId?: string;
}) {
  type Page = { items: Task[]; next: string | null };
  const [known] = useState(() => lastRead<Page>("/conversations"));
  const [rows, setRows] = useState<Task[]>(known?.items ?? []);
  const [next, setNext] = useState<string | null>(known?.next ?? null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(!known);
  const [pages, setPages] = useState(1);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    return () => request.current?.abort();
  }, []);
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
          const r: Page = await api("/conversations" +
            (cursor ? "?before=" + encodeURIComponent(cursor) : ""), undefined, undefined, controller.signal);
          loaded.push(...r.items.filter((t: Task) => !loaded.some(o => o.conversation_id === t.conversation_id)));
          cursor = r.next;
          if (!cursor) break;
        }
        if (!controller.signal.aborted) { setRows(loaded); setNext(cursor); setError(""); }
      } catch (e) { if (!controller.signal.aborted) { if (gone(e)) { setRows([]); setNext(null); } setError((e as Error).message); } }
      finally { loading = false; if (!controller.signal.aborted) setBusy(false); }
    }
    load();
    const timer = setInterval(load, 4000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [pages, selectedId]);
  return <section className="recent-conversations" aria-label={tr("Letzte Gespräche")} aria-busy={busy}>
    <h3>{tr("Letzte Gespräche")}</h3>
    {!rows.length && !error && <p className="muted" role="status">{tr(busy ? "Gespräche werden geladen …" : "Deine Gespräche erscheinen hier.")}</p>}
    {rows.map(row => <div className="recent-conversation-row" key={row.conversation_id}>
    <button className="list-row" disabled={busy}
      aria-current={row.conversation_id === selectedConversationId ? "true" : undefined}
      onClick={async () => {
        if (busy) return;
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setBusy(true); setError("");
        try {
          // The earlier turns are read beside the latest one, so they do not jump in above it later.
          const history = api(historyPath(row.id), undefined, undefined, controller.signal).catch(() => undefined);
          const task = await api<Task>("/conversations/" + row.conversation_id, undefined, undefined, controller.signal);
          await history;
          if (!controller.signal.aborted) open(task);
        } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
        finally { if (!controller.signal.aborted) setBusy(false); }
      }}>
      <span><strong>{row.title}</strong><small>
        <time dateTime={row.created}>{new Date(row.created).toLocaleString(locale(), { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</time>
        {" · "}{tr(stateLabel(row))}
      </small></span>
    </button>
    {row.can_delete && <button className="conversation-delete-button" disabled={busy}
      aria-label={tr("Gespräch löschen") + ": " + row.title}
      onClick={() => remove(row)}>{tr("Löschen")}</button>}
    </div>)}
    {next && <button disabled={busy} onClick={() => { setBusy(true); setPages(n => n + 1); }}>{tr("Mehr laden")}</button>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
