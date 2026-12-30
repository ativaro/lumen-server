import { useRunningAnswer } from "./running-answer";
import { tr, locale, order } from "./i18n";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, Copy, Plug, RotateCcw, Trash2 } from "lucide-react";
import { LumenHalo } from "./lumen-halo";
import { api, isWoken, needsAI, stateLabel, waitsForPart, waitsForProvider, type Said, Task } from "./api";
import { gone, lastRead } from "./read-requests";
import { useEngine } from "./engine-program";
import { isDesktopPresentation, isMobilePresentation, readAppRoute } from "./app-routes";

export { Answer } from "./answer";
import { Answer } from "./answer";

export function WakeStatus({ created }: { created?: string | number }) {
  const date = created == null ? null : new Date(created);
  return <p className="muted" role="status">
    <span>{tr("Automatisch fortgesetzt")}</span>
    {date && !Number.isNaN(date.getTime()) && <> <time dateTime={date.toISOString()} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</time></>}
  </p>;
}

export function ConversationMessages({ task, children, result, resend, again, cards }: { task: Task; children?: ReactNode; result?:ReactNode; resend?: (said: Said) => Promise<void>; again?: () => Promise<void>; cards?: ReactNode }) {
  const { result: words } = useRunningAnswer(result == null ? task.id : "", task.state, task.result);
  const [copied, setCopied] = useState(false), [error, setError] = useState("");
  useEffect(() => { setCopied(false); setError(""); }, [task.id, words]);
  const active = !["completed", "failed", "cancelled", "interrupted"].includes(task.state);
  const date = task.created && new Date(task.created);
  const time = date && !Number.isNaN(date.getTime()) ? <time dateTime={task.created} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</time> : null;
  return <>
    {isWoken(task) ? <WakeStatus created={task.created}/> : <div className="conversation-message-row conversation-message-row--user">
      <div className="conversation-message conversation-message--user user-message">{order(task.prompt)}</div>
      {time}
    </div>}
    <SaidMessages task={task} resend={resend}/>
    {cards}
    <div className="conversation-message-row conversation-message-row--assistant">
      <div className="conversation-speaker"><LumenHalo active={active && task.state !== "waiting_approval" && !waitsForProvider(task)}/><strong>Lumen</strong>{time}</div>
      <div className="conversation-message conversation-message--assistant">
        {!!task.outcomes?.length && <ol className="conversation-outcomes">
          {task.outcomes.map(row => <li key={row.id}>
            <strong>{row.title}</strong><p className="words">{row.body}</p>
          </li>)}
        </ol>}
        {result??(words ? <Answer text={words}/> : waitsForProvider(task) ? null : <p className="muted" role="status">{tr(active && task.state !== "waiting_approval" ? "Antwort wird vorbereitet …" : stateLabel(task))}</p>)}
        {task.error && <p className="error" role="alert">{tr(task.error)}</p>}
        <ProviderNote task={task}/>
        {again && <AgainButton run={again}/>}
      </div>
      {words && task.state !== "completed" && <small className="conversation-response-state" role="status">{tr(stateLabel(task))}</small>}
      {(words || children) && <div className="conversation-actions">
        {words && <button aria-label={tr(copied ? "Kopiert" : "Antwort kopieren")} title={tr(copied ? "Kopiert" : "Antwort kopieren")} onClick={async () => {
          try { await navigator.clipboard.writeText(words); setCopied(true); setError(""); }
          catch { setError(tr("Die Antwort konnte nicht in die Zwischenablage kopiert werden.")); }
        }}>{copied ? <Check size={15}/> : <Copy size={15}/>}</button>}
        {children}
      </div>}
      {error && <p className="error" role="alert">{error}</p>}
    </div>
  </>;
}

/** „Erneut versuchen“ (`POST /tasks/{id}/rerun`), wherever an answer stands. One key for a run until another one is
    repeated, so that a double click or a second try after a lost answer starts one task. */
export function useRerun() {
  const key = useRef({ task: "", id: "" });
  return (task: { id: string; revision: number }) => {
    if (key.current.task !== task.id) key.current = { task: task.id, id: crypto.randomUUID() };
    return api<Task>("/tasks/" + task.id + "/rerun", { revision: task.revision, request_id: key.current.id });
  };
}

/** At the answer that failed or was stopped: the same run once more. */
export function AgainButton({ run }: { run: () => Promise<unknown> }) {
  const [busy, setBusy] = useState(false);
  return <button type="button" className="secondary conversation-again" disabled={busy} onClick={async () => {
    setBusy(true);
    try { await run(); } finally { setBusy(false); }
  }}><RotateCcw size={16}/>{tr("Erneut versuchen")}</button>;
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

/** Which model worked where her replacement stood in, and why. */
function replacement(task: Task) {
  const answered = task.engine_trace?.stood_in, now = task.engine_trace?.fallback;
  // Once it answered, that stays said, however the run went on; before that, only what the run does with it now.
  const mark = answered ?? (now?.active || now?.failed ? now : null);
  if (!mark) return null;
  const text = !answered && now?.failed ? tr("Dein Ersatzmodell {0} konnte diesen Auftrag nicht übernehmen.")
    : mark.why === "quota" ? tr("Dein Ersatzmodell {0} ist eingesprungen, weil das Guthaben für {1} aufgebraucht war.")
    : mark.why === "down" ? tr("Dein Ersatzmodell {0} ist eingesprungen, weil {1} gestört oder nicht erreichbar war.")
    : tr("Dein Ersatzmodell {0} ist eingesprungen, weil {1} keine Anfragen annahm.");
  return text.replace("{0}", () => mark.model).replace("{1}", () => mark.from);
}

/** Said at the result of every run whose history the engine shortened (`engine_trace.shortened`), the same everywhere. */
function shortened(task: Pick<Task, "state" | "engine_trace">) {
  return task.state === "completed" && task.engine_trace?.shortened
    ? tr("Das war für das gewählte Modell zu viel auf einmal. Lumen hat einen Teil zusammengefasst und kann dabei Einzelheiten übersehen haben.") : null;
}
export function Shortened({ task }: { task: Pick<Task, "state" | "engine_trace"> }) {
  const said = shortened(task);
  return said ? <p className="muted">{said}</p> : null;
}

/** A page the reader could not read is missing in a copy: said where the copy is listed. */
export function Unread({ pages }: { pages?: number[] }) {
  return pages?.length ? <> · {tr("Nicht gelesen, Seite:")} {pages.join(", ")}</> : null;
}

/** The way to set up an AI, where there is none. A window of Lumen Desktop has no settings: Chat's opens them in the
 *  browser, the other windows open no link at all (`_new_window` of `server_app_window.py`). The session of the phone
 *  app may not change the AI (`provider::browser`). Where no link leads there, the place is named. */
export function ConnectAI() {
  if (isMobilePresentation() || isDesktopPresentation() && readAppRoute().page !== "chat") return <p className="muted">{tr("Die KI verbindest du im Browser unter Einstellungen → KI und Modelle.")}</p>;
  return <a className="secondary connect-ai" href="/?app=settings&section=provider" {...isDesktopPresentation() ? { target: "_blank", rel: "noopener noreferrer" } : {}}><Plug size={16}/>{tr("KI verbinden")}</a>;
}

/** What a limit of the model provider means for the run: Lumen waits for the next attempt, or
 * the refusal stands. The provider's own words only as plain text, marked as theirs. */
export function ProviderNote({ task }: { task: Task }) {
  const replaced = replacement(task), summarized = shortened(task);
  const note = task.engine_trace?.provider;
  const active = !["completed", "failed", "cancelled", "interrupted"].includes(task.state);
  // A queued run on the server that needs the engine: it may be waiting for Lumen to have loaded it.
  const engine = useEngine(task.state === "queued" && task.target === "server" && ["assistant", "text_transform", "compose_pdf"].includes(task.kind ?? ""));
  if (note?.state === "setup") return needsAI(task) ? <ConnectAI/> : null;
  if (!note || note.state === "waiting" && !active) return (replaced || engine || summarized) && <div className="provider-note" role="status">{summarized && <p>{summarized}</p>}{replaced && <p>{replaced}</p>}{engine && <p>{engine}</p>}</div>;
  const until = note.until ? new Date(note.until) : null;
  const known = until && !Number.isNaN(until.getTime());
  const day = known ? until.toDateString() === new Date().toDateString() ? until.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })
    : until.toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "";
  if (note.lumen) return <div className="provider-note" role="status">
    {summarized && <p>{summarized}</p>}
    {replaced && <p>{replaced}</p>}
    <p>{tr(note.lumen)}{note.state === "waiting" && day && <> {tr("Nächster Versuch:")} {day}</>}</p>
  </div>;
  return <div className="provider-note" role="status">
    {summarized && <p>{summarized}</p>}
    {replaced && <p>{replaced}</p>}
    {engine && <p>{engine}</p>}
    {note.state === "waiting" ? <p>{day ? <>{tr("Wartet auf das Modell. Nächster Versuch:")} {day}</> : tr("Wartet auf das Modell")}</p>
      : day && <p>{tr("Laut Modellanbieter frühestens wieder ab")} {day}.</p>}
    {note.quote && <p className="muted">{tr("Der Modellanbieter schreibt:")} {tr("„{0}“").replace("{0}", () => note.quote!)}</p>}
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
          {dialog ? <ConversationMessages task={row}/> : <>{isWoken(row) ? <WakeStatus created={row.created}/> : <div className="user-message">{order(row.prompt)}</div>}<SaidMessages task={row}/><Answer text={row.result || ""}/><ProviderNote task={row}/></>}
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
    <button className="list-row" title={row.title} disabled={busy}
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
      title={tr("Gespräch löschen")} onClick={() => remove(row)}><Trash2 size={16}/></button>}
    </div>)}
    {next && <button disabled={busy} onClick={() => { setBusy(true); setPages(n => n + 1); }}>{tr("Mehr laden")}</button>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
