import { useEffect, useRef, useState } from "react";
import { LockKeyhole, X } from "lucide-react";
import { api, stateLabel, waitsForProvider, type Task } from "./api";
import { Answer } from "./answer";
import { ProviderNote } from "./conversations";
import { tr } from "./i18n";
import type { Doc } from "./knowledge";
import { LumenHalo } from "./lumen-halo";
import { RunCards, useWoken } from "./run-cards";
import { ToolActivity } from "./tool-activity";

// Requests to the model, not behaviour of this page: Lumen answers through its own tools.
const preview = "Zeig mir jede Änderung an der Notiz zuerst als Vorschlag zur Vorschau. Ich entscheide selbst, ob sie übernommen wird.";
const requests = [
  ["Kurz zusammenfassen", "Fasse die angehängte Notiz kurz zusammen und schlage vor, die Zusammenfassung an den Anfang der Notiz zu setzen."],
  ["Aufräumen und gliedern", "Räume die angehängte Notiz auf und gliedere sie übersichtlich, ohne Inhalte wegzulassen."],
] as const;
const terminal = (task: Task) => ["completed", "failed", "cancelled", "interrupted"].includes(task.state);

/** A sheet over the open note: Lumen proposes a change to its saved state, the user decides. */
export function NoteDiscuss({doc, readOnly, canCreate, flush, allow, changed, close}: {
  doc: Doc; readOnly: boolean; canCreate: boolean;
  /** Saves what is not saved yet and gives the saved note. */
  flush: () => Promise<Doc>; allow: () => void; changed: () => void; close: () => void;
}) {
  const [task, setTask] = useState<Task | null>(null), [prompt, setPrompt] = useState(""), [asked, setAsked] = useState(""),
    [busy, setBusy] = useState(false), [error, setError] = useState("");
  const sheet = useRef<HTMLElement>(null), alive = useRef(true);
  useEffect(() => { alive.current = true; sheet.current?.focus(); return () => { alive.current = false; }; }, []);
  useEffect(() => {
    // Escape closes the sheet wherever the focus is, unless a menu or dialog is open above it.
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented && !document.querySelector(":popover-open, dialog[open]")) close(); };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [close]);
  const active = !!task && !terminal(task);
  useWoken(task, setTask);
  useEffect(() => {
    if (!task || !active) return;
    const controller = new AbortController(); let fetching = false;
    const timer = setInterval(async () => {
      if (fetching || document.hidden) return;
      fetching = true;
      try {
        const next = await api<Task>("/tasks/" + task.id, undefined, undefined, controller.signal);
        if (!controller.signal.aborted) setTask(next);
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    }, 1500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [task?.id, active]);
  // A finished run may have applied a change through a collection rule the user set.
  useEffect(() => { if (task && terminal(task)) changed(); }, [task?.id, task?.state]);
  async function run(fn: () => Promise<Task>) {
    if (busy) return;
    setBusy(true); setError("");
    try { const next = await fn(); if (alive.current) { setTask(next); setPrompt(""); } }
    catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  }
  const ask = (text: string) => run(async () => {
    // Lumen reads the saved state: what she just typed goes first.
    const now = await flush();
    const next = await api<Task>("/tasks", {
      prompt: text.trim() + "\n\n" + tr(preview), kind: "assistant",
      attachments: [{id: now.id, kind: "note", revision: now.revision, mode: "reference"}],
      ...(task ? {parent_id: task.id} : {}), idempotency_key: crypto.randomUUID(),
    });
    setAsked(text.trim());
    return next;
  });
  let body;
  if (!doc.ai_allowed) body = <>
    <p><LockKeyhole size={16}/> {tr("Diese Notiz ist für Lumen gesperrt. Lumen kann sie nicht lesen.")}</p>
    <button className="secondary" disabled={readOnly} onClick={allow}>{tr("Lesen für diese Notiz erlauben")}</button>
  </>;
  else if (!task) body = null;
  else body = <>
    <p className="note-discuss-request">{tr("Du")}: „{asked}“</p>
    <ToolActivity task={task}/>
    {active && !waitsForProvider(task) && (task.state === "waiting_approval" ? <p role="status">{tr(stateLabel(task))}</p>
      : <p role="status" className="note-discuss-working"><LumenHalo active size={18}/>{tr("Lumen arbeitet")} …</p>)}
    {task.result && <Answer text={task.result}/>}
    {task.error && <p className="error" role="alert">{tr(task.error)}</p>}
    <ProviderNote task={task}/>
    {!active && !task.result && !task.error && <p role="status">{tr(stateLabel(task))}</p>}
    <RunCards task={task} writable={!readOnly} navigation changed={changed}/>
    {active && <button className="secondary" disabled={busy} onClick={() => void run(() => api<Task>("/tasks/" + task.id + "/cancel", {}))}>{tr("Stoppen")}</button>}
  </>;
  const canAsk = doc.ai_allowed && !active;
  return <aside ref={sheet} tabIndex={-1} className="note-discuss" aria-label={tr("Mit Lumen besprechen")}>
    <header><h2>{tr("Mit Lumen besprechen")}</h2>
      <button className="knowledge-icon" aria-label={tr("Schließen")} title={tr("Schließen")} onClick={close}><X size={16}/></button></header>
    <p className="note-discuss-note">{tr("Notiz")}: {doc.title}</p>
    {body}
    {canAsk && <form onSubmit={e => { e.preventDefault(); if (prompt.trim()) void ask(prompt); }}>
      {!task && <p className="muted">{tr("Lumen ändert nichts ohne deine Erlaubnis. Du siehst zuerst einen Vorschlag.")}</p>}
      {!task && requests.map(([label, text]) => <button type="button" key={label} className="secondary" disabled={busy || !canCreate}
        onClick={() => void ask(tr(text))}>{tr(label)}</button>)}
      <textarea aria-label={tr("Frage an Lumen")} rows={3} value={prompt} disabled={busy || !canCreate}
        placeholder={tr(task ? "Noch etwas fragen …" : "Oder sag Lumen, was mit dieser Notiz passieren soll …")}
        onChange={e => setPrompt(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (prompt.trim()) void ask(prompt); } }}/>
      <button className="primary" disabled={busy || !canCreate || !prompt.trim()}>{tr("Senden")}</button>
    </form>}
    {error && <p className="error" role="alert">{error}</p>}
  </aside>;
}
