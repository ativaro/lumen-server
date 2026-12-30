import { useEffect, useRef, useState } from "react";
import { Clock, Plus } from "lucide-react";
import type { Entry } from "./code-library";
import { api, stateLabel } from "./api";
import { AutomationBudget } from "./automation-budget";
import { tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import { RoutineDetail } from "./routine-detail";
import { RoutineEditor } from "./routine-editor";
import { useChats, watchText } from "./routine-chat";
import { isWake, Wakes } from "./routine-wakes";
import { cronText, plannedTime, routineTime, routineZone } from "./routine-words";

export type Action = (fn: () => Promise<unknown>) => Promise<void>;
export type Routine = {
  id: string; name: string; prompt: string; trigger: string; interval_minutes: number; cron: string;
  timezone: string; source_ids: string[]; service_refs: { id: string }[];
  enabled: boolean; revision: number; next_run: string | null; project_error: string; can_write: boolean; schedule_invalid?: boolean; only_new?: boolean;
  /** Pieces of the sender line: of a start on new mail, only mail from one of them starts the run. */
  senders?: string[];
  mail_account?: string | null; mail_folder?: "INBOX";
  /** For a start on a chat message: the one chat it watches, and words of the message it is narrowed to. */
  chat_id?: string | null; words?: string[];
  code_entry_id?: string | null; event_key: boolean;
  event_last?: { at: string; event: string; outcome: string } | null; last_run?: { state: string; waits_for_part?: boolean; created: string } | null;
  /** "lumen": a wake Lumen set for itself in the conversation `wake_conversation`; otherwise set up by the person. */
  origin?: string; wake_conversation?: string | null; once?: boolean; ended?: string | null; until?: string | null;
  /** What a wake waits for: a computer or a command; `name` is empty for Lumen's own computer. */
  awaits?: { name: string } | null;
  /** Set after Lumen read content that is not the person's; `edited`: Lumen changed the text after setting it; `pending`: events waiting for the end of the quiet time. */
  after_foreign?: boolean; edited?: string | null; pending?: unknown[];
  /** „Erst nachsehen“: the command that runs before a start by the clock, whether it runs now, whether what it found
   *  waits for its start (budget, a run still under way), and what it last found. */
  check_command?: string; check_claim?: string; looking?: boolean; waiting?: boolean;
  check_last?: { at: string; outcome: "news" | "nothing" | "failed"; reason?: string; open?: string; missing?: string; partial?: string; found?: boolean } | null;
};

export function CheckCommand({ routine }: { routine: Routine }) {
  return <>
    <p>{tr("Soll gelten:")} {routine.check_claim}</p>
    <details>
      <summary>{tr("Befehl anzeigen")}</summary>
      <pre className="routine-wake-check">{routine.check_command}</pre>
    </details>
  </>;
}

/** When Lumen last looked before a start, and what came of it; empty for a routine that does not. */
export function lookText(routine: Routine): string {
  if (routine.looking) return tr("Lumen sieht gerade nach …");
  if (!routine.check_command) return "";
  const last = routine.check_last;
  if (!last) return tr("Noch nicht nachgesehen.");
  if (routine.check_claim) {
    const status = last.outcome === "failed" ? tr("konnte nicht nachsehen:") + " " + tr(last.reason)
      : last.outcome === "news" ? tr("es fehlt:") + " " + last.missing + (last.partial ? " (" + tr(last.partial) + ")" : "") : tr("nichts fehlt");
    return tr("Zuletzt nachgesehen:") + " " + routineTime(last.at) + " · " + status
      + (last.found === false ? " · " + tr("Hat noch nie etwas Fehlendes gefunden.") : "")
      + (routine.waiting ? " " + tr("Der Lauf startet später.") : "");
  }
  const found = last.outcome === "failed" ? tr("Nachsehen ging nicht:") + " " + tr(last.reason)
    : tr(last.outcome === "news" ? "Es gab etwas Neues." : "Nichts Neues.");
  return tr("Zuletzt nachgesehen:") + " " + routineTime(last.at) + " · " + found
    + (routine.waiting ? " " + tr("Der Lauf startet später.") : "");
}

/** What an event did, in the words of the status lines. */
export const eventOutcomes: Record<string, string> = {
  started: "Lauf gestartet",
  duplicate: "Bereits bekannt, kein zweiter Lauf",
  closed: "Abgelehnt: Routine ist pausiert",
  busy: "Abgelehnt: Routine war noch nicht fertig",
  // Only events recorded earlier: the quiet time refuses no event any more.
  quiet: "Abgelehnt: Ruhezeit",
  later: "Angenommen, startet nach der Ruhezeit",
  dropped: "Nicht übernommen: zu viele wartende Ereignisse",
  burst: "Abgelehnt: zu viele Starts in kurzer Zeit",
  budget: "Abgelehnt: KI-Budget ausgeschöpft",
  invalid: "Abgelehnt: Meldung nicht lesbar",
  too_large: "Abgelehnt: Meldung zu groß",
};

export const isEvent = (routine: Routine) => routine.trigger === "external";
/** A start on something new (a note, a file, a mail): it has no time of its own, its next_run only paces the look. */
export const onNews = (routine: Routine) => ["document.changed", "file.created", "mail.received", "chat.message", "meeting.ended"].includes(routine.trigger);

export function startLabel(routine: Routine): [string, string] {
  const [kind, text] = begins(routine);
  const timed = ["schedule", "interval"].includes(routine.trigger);
  const note = routine.once ? " · " + tr("nur beim nächsten Mal")
    : timed && routine.only_new ? " · " + tr("nur wenn es Neues gibt") : "";
  return [kind, text + note + (timed ? routineZone(routine.timezone) : "")];
}
function begins(routine: Routine): [string, string] {
  if (routine.trigger === "external") return [tr("Externes Ereignis"), tr(routine.event_key ? "Schlüssel eingerichtet" : "Noch kein Schlüssel")];
  if (routine.trigger === "document.changed") return [tr("Änderung"), tr("Bei einer geänderten Notiz")];
  if (routine.trigger === "file.created") return [tr("Änderung"), tr("Bei einer neuen Datei")];
  if (routine.trigger === "mail.received") {
    const text = routine.senders?.length ? tr("Bei neuer Mail von {0}").replace("{0}", routine.senders.join(", ")) : tr("Bei neuer Mail");
    return [tr("Änderung"), routine.mail_account ? text + " · " + tr("Gewählter Posteingang") : text];
  }
  if (routine.trigger === "chat.message") return [tr("Änderung"), watchText(routine)];
  if (routine.trigger === "meeting.ended") return [tr("Änderung"), tr("Nach einer mitgeschriebenen Besprechung")];
  if (routine.trigger !== "schedule") return [tr("Regelmäßig"), routine.interval_minutes === 1 ? tr("Jede Minute") : tr("Alle {0} Minuten").replace("{0}", String(routine.interval_minutes))];
  return [tr("Zeitplan"), cronText(String(routine.cron))];
}

const views = [["all", "Alle Routinen"], ["clock", "Zeitpläne"], ["event", "Ereignisse"], ["paused", "Pausiert"]] as const;
type View = typeof views[number][0];
const inView = (routine: Routine, view: View) =>
  view === "all" || (view === "paused" ? !routine.enabled : view === "event" ? isEvent(routine) : !isEvent(routine));

export function Routines({ canCreate, action, openCode, openConversation, ask, onDirty, me, chat, chatSeen }: {
  canCreate: boolean; action: Action; openCode?: (id: string) => void; openConversation?: (id: string) => void; ask?: (text: string) => void; onDirty: (dirty: boolean) => void;
  /** The person, for the names of her chats; `chat`: the chat whose menu asked for a routine on its messages, `chatSeen` once it is taken. */
  me: string; chat?: string; chatSeen?: () => void;
}) {
  const chats = useChats(me);
  const [rows, setRows] = useState<Routine[]>([]);
  const [codeRows, setCodeRows] = useState<Entry[]>([]);
  const [nextPage, setNextPage] = useState<number | null>(null);
  const loadingCode = useRef(false);
  async function loadCode(offset: number) {
    if (loadingCode.current) return;
    loadingCode.current = true;
    try {
      const result = await api<{items: Entry[]; next: number | null}>("/code-library?kind=automation&editor=routine&archived=false&offset=" + offset);
      setCodeRows(previous => offset ? [...previous, ...result.items] : result.items);
      setNextPage(result.next);
    } finally {
      loadingCode.current = false;
    }
  }
  useEffect(() => { if (openCode) void action(() => loadCode(0)); }, []);
  const [view, setView] = useState<View>("all");
  const [page, setPage] = useState<{ kind: "list" } | { kind: "edit"; id?: string; chat?: string } | { kind: "detail"; id: string }>(chat ? { kind: "edit", chat } : { kind: "list" });
  useEffect(() => { if (chat) chatSeen?.(); }, []);
  const load = async () => setRows(await api<Routine[]>("/routines"));
  useEffect(() => { void action(load); }, []);
  useEffect(() => () => onDirty(false), [onDirty]);

  if (page.kind === "edit")
    return <RoutineEditor action={action} routine={rows.find(row => row.id === page.id)} ask={ask} onDirty={onDirty} chats={chats} chat={page.chat}
      onClose={id => { onDirty(false); void action(load); setPage(id ? { kind: "detail", id } : { kind: "list" }); }} />;
  const shown = rows.find(row => page.kind === "detail" && row.id === page.id);
  if (shown)
    return <RoutineDetail routine={shown} action={action} reload={load}
      onBack={() => setPage({ kind: "list" })} onEdit={() => setPage({ kind: "edit", id: shown.id })} />;

  // The wakes Lumen set for itself have their own list below; the views are the person's routines.
  const own = rows.filter(row => !isWake(row));
  const wakes = rows.filter(isWake);
  const linked = new Set(own.map(row => row.code_entry_id));
  const additional = codeRows.filter(row => !linked.has(row.id));
  const additionalIn = (filter: View) => additional.filter(row => filter === "all" || (filter === "paused" && !row.block_trigger_enabled));
  const visibleCode = additionalIn(view);
  const visible = own.filter(row => inView(row, view));
  return (
    <div className="routine-layout">
      <nav className="routine-views" aria-label={tr("Routinen")}>
        <p className="eyebrow">{tr("ROUTINEN")}</p>
        {views.map(([id, label]) => (
          <button key={id} type="button" aria-current={view === id ? "true" : undefined} onClick={() => setView(id)}>
            <span>{tr(label)}</span><small>{own.filter(row => inView(row, id)).length + additionalIn(id).length}</small>
          </button>
        ))}
      </nav>
      <div className="routine-main">
        <PageTitle eyebrow={tr("CODE & AUTOMATION · ROUTINEN")} title={tr("Routinen")}>
          <button className="primary" disabled={!canCreate} onClick={() => setPage({ kind: "edit" })}><Plus size={17} />{tr("Neue Routine")}</button>
        </PageTitle>
        <p className="muted">{tr("Eine Routine erledigt eine vereinbarte Aufgabe für dich. Sie startet nach Zeitplan, bei einer Änderung, bei neuer Mail oder wenn dein Haus etwas meldet. Hier siehst du, was zuletzt passiert ist.")}</p>
        {own.length === 0 && additional.length === 0
          ? <section className="panel"><Empty icon={Clock} title={tr("Dein Rhythmus. Deine Regeln.")} text={tr("Lege deine erste Routine an. Du entscheidest, wann sie startet und was sie darf.")} /></section>
          : (
            <div className="routine-table">
              <table>
                <thead><tr><th>{tr("Routine")}</th><th>{tr("Start")}</th><th>{tr("Zuletzt")}</th><th>{tr("Status")}</th><th>{tr("Aktion")}</th></tr></thead>
                <tbody>
                  {visible.map(r => {
                    const [start, detail] = startLabel(r);
                    const waiting = isEvent(r) && !r.event_key;
                    const event = isEvent(r) ? r.event_last : null;
                    return (
                      <tr key={r.id}>
                        <th scope="row">{r.name}{r.project_error && <small role="status">{tr(r.project_error)}</small>}</th>
                        <td>{start}<small>{detail}</small>{r.check_command && <small>{r.check_claim ? tr("Soll gelten:") + " " + r.check_claim : <code className="routine-wake-check">{r.check_command}</code>}</small>}</td>
                        <td>
                          {event ? tr(eventOutcomes[event.outcome] || event.outcome) : r.last_run ? tr(stateLabel(r.last_run)) : tr(isEvent(r) ? "Noch kein Ereignis" : "Noch kein Lauf")}
                          <small>{event ? routineTime(event.at) : r.last_run ? routineTime(r.last_run.created)
                            : ""}{!isEvent(r) && !onNews(r) && r.enabled && !r.schedule_invalid && r.next_run ? (r.last_run ? " · " : "") + plannedTime(r.next_run, "Nächster Lauf:", r.timezone) : ""}</small>
                        </td>
                        <td><span className="routine-status" data-on={r.enabled && !waiting && !r.schedule_invalid}>{tr(waiting ? "Nicht verbunden" : r.enabled && r.schedule_invalid ? "Zeitplan ungültig – bitte korrigieren" : r.enabled ? (isEvent(r) ? "Aktiv · wartet" : "Aktiv") : "Pausiert")}</span></td>
                        <td>
                          <div className="routine-row-actions">
                            <button type="button" onClick={() => setPage({ kind: "detail", id: r.id })}>{tr("Öffnen")}</button>
                            <button type="button" className="secondary" disabled={!r.can_write} onClick={() => action(async () => {
                              await api("/routines/" + r.id, { enabled: !r.enabled, revision: r.revision }, "PATCH");
                              await load();
                            })}>{tr(r.enabled ? "Pausieren" : "Aktivieren")}</button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                  {visibleCode.map(row => (
                    <tr key={row.id}>
                      <th scope="row">{row.title}</th><td>{tr("Lumen Code")}</td><td>–</td>
                      <td><span className="routine-status" data-on={!!row.block_trigger_enabled}>{tr(row.block_trigger_enabled ? "Aktiv" : "Pausiert")}</span></td>
                      <td><button type="button" onClick={() => openCode?.(row.id)}>{tr("Öffnen")}</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {visible.length === 0 && visibleCode.length === 0 && <p role="status" className="muted">{tr("In dieser Ansicht gibt es gerade keine Routine.")}</p>}
            </div>
          )}
        {nextPage !== null && <button type="button" onClick={() => void action(() => loadCode(nextPage))}>{tr("Weitere laden")}</button>}
        <Wakes rows={wakes} action={action} reload={load} openConversation={openConversation} />
        <AutomationBudget />
      </div>
    </div>
  );
}
