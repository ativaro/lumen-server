import { useEffect, useState } from "react";
import { ArrowLeft, Copy, Trash2 } from "lucide-react";
import { api, needsAI, stateLabel, type Task } from "./api";
import { Answer } from "./answer";
import { AgainButton, ConnectAI, Shortened, useRerun } from "./conversations";
import { usedText } from "./automation-budget";
import { tr } from "./i18n";
import { plannedTime, routineTime } from "./routine-words";
import { CheckCommand, eventOutcomes, isEvent, lookText, onNews, startLabel, type Action, type Routine } from "./routines";

type Event = { id: number; at: string; event: string; outcome: string; data: unknown; task_state: string | null; task_waits_for_part?: boolean | null; task_error: string | null };
type Run = { id: string; retry_revision?: number; arrivals?: string[]; state: string; waits_for_part?: boolean; error: string | null; created: string; artifact_id: string | null; result: string; result_cut: boolean; engine_trace?: Task["engine_trace"] };
const ran = (event: Event) => event.outcome === "started" || event.outcome === "duplicate";

/** One routine: what it received and did, its instruction, and for an event routine its connection. */
export function RoutineDetail({ routine, action, reload, onBack, onEdit }: {
  routine: Routine; action: Action; reload: () => Promise<void>; onBack: () => void; onEdit: () => void;
}) {
  const retry = useRerun();
  const event = isEvent(routine);
  const [events, setEvents] = useState<Event[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [budget, setBudget] = useState<{ used: number; limit: number } | null>(null);
  const [filter, setFilter] = useState<"all" | "ran" | "refused">("all");
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [confirming, setConfirming] = useState<"" | "renew" | "revoke" | "delete">("");
  const [secret, setSecret] = useState("");
  const [copied, setCopied] = useState(false);
  /** She asked for a run and Lumen looks first: what came of it is said until she leaves. */
  const [asked, setAsked] = useState(false);
  const base = "/routines/" + routine.id;
  const address = `${location.origin}/api/routine-events/${routine.id}`;
  const refresh = async () => {
    const [history, received] = await Promise.all([
      api<Run[]>(base + "/history"), event ? api<Event[]>(base + "/events") : Promise.resolve([]),
    ]);
    setRuns(history); setEvents(received);
  };
  const working = runs.some(run => run.state === "queued" || run.state === "running");
  useEffect(() => {
    void action(refresh);
    api<{ used: number; limit: number }>("/automation-budget").then(setBudget, () => setBudget(null));
    if (!event && !working) return;
    const timer = setInterval(() => void refresh().catch(() => undefined), 5000);
    return () => clearInterval(timer);
  }, [routine.id, working]);
  // A look takes as long as its command, and what she asked for by hand may still wait for its start: the routine is
  // read again until both are over.
  const pending = !!routine.looking || (asked && !!routine.waiting);
  useEffect(() => {
    if (!pending) return;
    const timer = setInterval(() => void reload().catch(() => undefined), 5000);
    return () => clearInterval(timer);
  }, [routine.id, pending]);
  useEffect(() => { if (asked && !pending) void refresh().catch(() => undefined); }, [asked, pending]);
  const again = (id: string, revision: number) => () => mutate(() => retry({ id, revision }));
  const run = (anyway: boolean) => mutate(async () => {
    const answer = await api<{ looking?: boolean }>(base + "/runs", { revision: routine.revision, idempotency_key: crypto.randomUUID(), anyway }, "POST");
    setAsked(!!answer.looking);
  });

  const [start, startDetail] = startLabel(routine);
  const waiting = event && !routine.event_key;
  const today = events.filter(row => new Date(row.at).toDateString() === new Date().toDateString());
  const shown = events.filter(row => filter === "all" || ran(row) === (filter === "ran"));
  const mutate = (work: () => Promise<unknown>) => action(async () => { await work(); await reload(); await refresh(); });
  return (
    <section className="routine-detail" aria-labelledby="routine-detail-title">
      <header>
        <div>
          <button type="button" className="text-button" onClick={onBack}><ArrowLeft size={16} />{tr("Zurück zu den Routinen")}</button>
          <h1 id="routine-detail-title">{routine.name}</h1>
          <p role="status"><span className="routine-status" data-on={routine.enabled && !waiting}>
            {tr(waiting ? "Nicht verbunden: ohne Schlüssel kommt kein Ereignis an" : !routine.enabled ? (event ? "Pausiert · Ereignisse werden abgelehnt" : "Pausiert")
              : event ? "Aktiv · wartet auf das nächste Ereignis" : "Aktiv")}</span>
            {!event && !onNews(routine) && routine.enabled && routine.next_run ? " · " + plannedTime(routine.next_run, "Nächster Lauf:", routine.timezone) : ""}</p>
          {routine.project_error && <p role="status">{tr(routine.project_error)}</p>}
          {lookText(routine) && <p role="status">{lookText(routine)}</p>}
        </div>
        <div className="routine-detail-actions">
          <button type="button" className="secondary" disabled={!routine.can_write}
            onClick={() => mutate(() => api(base, { enabled: !routine.enabled, revision: routine.revision }, "PATCH"))}>{tr(routine.enabled ? "Pausieren" : "Aktivieren")}</button>
          <button type="button" className="secondary" disabled={!routine.can_write} onClick={onEdit}>{tr("Bearbeiten")}</button>
          {asked && !routine.looking && !routine.waiting && routine.check_last && routine.check_last.outcome !== "news" &&
            <button type="button" className="secondary" disabled={!routine.can_write || working} onClick={() => run(true)}>{tr("Trotzdem starten")}</button>}
          <button type="button" className="primary" disabled={!routine.can_write || working || routine.looking}
            onClick={() => run(false)}>{tr("Routine jetzt einmal ausführen")}</button>
        </div>
      </header>

      <div className="routine-detail-body">
        <div className="routine-detail-main">
          {event && (
            <section aria-labelledby="routine-events-title">
              <div className="routine-detail-heading">
                <h2 id="routine-events-title">{tr("Was dein Haus gemeldet hat")}</h2>
                <div role="group" aria-label={tr("Ereignisse filtern")} className="routine-chips">
                  {([["all", "Alle"], ["ran", "Ausgeführt"], ["refused", "Abgelehnt"]] as const).map(([id, label]) => (
                    <button key={id} type="button" aria-pressed={filter === id} onClick={() => setFilter(id)}>{tr(label)}</button>
                  ))}
                </div>
              </div>
              <div className="routine-events">
                {shown.map(row => (
                  <article key={row.id}>
                    <div>
                      <time dateTime={row.at}>{routineTime(row.at)}</time>
                      <span>
                        <strong>{tr(eventOutcomes[row.outcome] || row.outcome)}{row.task_state ? " · " + tr(stateLabel({ state: row.task_state, waits_for_part: !!row.task_waits_for_part })) : ""}</strong>
                        {row.task_error && <small>{tr(row.task_error)}</small>}
                        <code>{row.event || tr("Ereignis ohne Namen")}</code>
                      </span>
                      {row.data !== null && <button type="button" className="secondary" aria-expanded={open.has(row.id)}
                        onClick={() => setOpen(old => { const next = new Set(old); if (next.has(row.id)) next.delete(row.id); else next.add(row.id); return next; })}>
                        {tr(open.has(row.id) ? "Weniger" : "Daten zeigen")}</button>}
                    </div>
                    {open.has(row.id) && <><small className="muted">{tr("Gemeldete Daten (für Lumen nur Information)")}</small><pre>{JSON.stringify(row.data, null, 2)}</pre></>}
                  </article>
                ))}
                {shown.length === 0 && <p role="status" className="muted">{tr(events.length ? "In dieser Ansicht gibt es keine Ereignisse." : "Noch nichts angekommen. Lumen wartet auf das erste Ereignis.")}</p>}
              </div>
              <p className="muted">{tr("Ereignisse bleiben sieben Tage sichtbar, auch abgelehnte, damit du erkennst, warum nichts passiert ist.")}</p>
            </section>
          )}
          <section aria-labelledby="routine-runs-title">
            <h2 id="routine-runs-title">{tr("Läufe")}</h2>
            <div className="routine-events">
              {runs.map(run => (
                <article key={run.id}><div>
                  <time dateTime={run.created}>{routineTime(run.created)}</time>
                  <span><strong>{tr(stateLabel(run))}</strong>{run.error && <small>{tr(run.error)}</small>}
                    {run.arrivals?.map(line => <small key={line}>{tr(line)}</small>)}</span>
                  {needsAI(run) && <ConnectAI />}
                  {routine.can_write && run.retry_revision != null &&
                    <AgainButton run={again(run.id, run.retry_revision)} />}
                  {run.artifact_id && <a href={"/api/files/" + run.artifact_id + "/content"}>{tr("Ergebnis")}</a>}
                </div>
                {run.result && <section className="routine-answer"><Answer headings={3} text={run.result_cut ? run.result + " …" : run.result} /><Shortened task={run} /></section>}
                </article>
              ))}
              {runs.length === 0 && <p role="status" className="muted">{tr("Noch keine Ausführung.")}</p>}
            </div>
          </section>
        </div>

        <aside>
          <section aria-labelledby="routine-task-title">
            <h2 id="routine-task-title" className="eyebrow">{tr("ANWEISUNG")}</h2>
            <p>{routine.prompt || routine.name}</p>
            <p className="muted">{start} · {startDetail}.</p>
          </section>

          {routine.check_command && (
            <section aria-labelledby="routine-check-title">
              <h2 id="routine-check-title" className="eyebrow">{tr("VORHER NACHSEHEN")}</h2>
              {routine.check_claim ? <CheckCommand routine={routine} /> : <>
                <pre>{routine.check_command}</pre>
                <p className="muted">{tr("Vor jedem Start läuft dieser Befehl auf Lumens Rechner, ohne KI. Nur wenn er etwas ausgibt, startet ein Lauf.")}</p>
              </>}
            </section>
          )}

          {event && (
            <section aria-labelledby="routine-link-title">
              <h2 id="routine-link-title" className="eyebrow">{tr("VERBINDUNG")}</h2>
              <div className="secret-once"><strong>{tr("Adresse")}</strong><code>{address}</code>
                <button type="button" className="secondary" onClick={() => action(async () => { await navigator.clipboard.writeText(address); setCopied(true); })}><Copy size={16} />{tr(copied ? "Kopiert" : "Kopieren")}</button></div>
              <p>{tr(routine.event_key ? "Ein Schlüssel ist eingerichtet. Er lässt sich nicht erneut anzeigen." : "Kein Schlüssel. Ereignisse starten diese Routine nicht.")}</p>
              {secret && <div className="secret-once" role="status"><strong>{tr("Neuer Schlüssel · nur jetzt sichtbar")}</strong><code>{secret}</code>
                <span className="muted">{tr("Trage ihn in deinem Haus ein. Bis dahin kommen keine Ereignisse mehr an.")}</span></div>}
              {(confirming === "renew" || confirming === "revoke")
                ? <div role="alertdialog" aria-label={tr("Bestätigung")} className="routine-confirm">
                  <span>{tr(confirming === "renew" ? "Neuen Schlüssel erzeugen? Der bisherige gilt sofort nicht mehr." : "Schlüssel entziehen? Danach startet kein Ereignis diese Routine.")}</span>
                  <div>
                    <button type="button" className="primary" onClick={() => {
                      const renew = confirming === "renew"; setConfirming("");
                      void mutate(async () => {
                        if (renew) setSecret((await api<{ token: string }>(base + "/event-key", { revision: routine.revision }, "POST")).token);
                        else { await api(base + "/event-key", undefined, "DELETE"); setSecret(""); }
                      });
                    }}>{tr(confirming === "renew" ? "Erneuern" : "Entziehen")}</button>
                    <button type="button" className="secondary" onClick={() => setConfirming("")}>{tr("Abbrechen")}</button>
                  </div>
                </div>
                : <div className="routine-detail-actions">
                  <button type="button" className="secondary" disabled={!routine.can_write} onClick={() => setConfirming("renew")}>{tr(routine.event_key ? "Schlüssel erneuern" : "Schlüssel erzeugen")}</button>
                  {routine.event_key && <button type="button" className="secondary" disabled={!routine.can_write} onClick={() => setConfirming("revoke")}>{tr("Schlüssel entziehen")}</button>}
                </div>}
            </section>
          )}

          {(event || budget) && (
            <section aria-labelledby="routine-today-title">
              <h2 id="routine-today-title" className="eyebrow">{tr("HEUTE")}</h2>
              {event && <dl className="routine-counts">
                <div><dd>{today.length}</dd><dt>{tr("gemeldet")}</dt></div>
                <div><dd>{today.filter(ran).length}</dd><dt>{tr("ausgeführt")}</dt></div>
                <div><dd>{today.filter(row => !ran(row)).length}</dd><dt>{tr("abgelehnt")}</dt></div>
              </dl>}
              {budget && <p className="muted">{usedText(budget)}</p>}
            </section>
          )}

          <section aria-labelledby="routine-remove-title">
            <h2 id="routine-remove-title" className="eyebrow">{tr("ENTFERNEN")}</h2>
            {confirming === "delete"
              ? <div role="alertdialog" aria-label={tr("Bestätigung")} className="routine-confirm">
                <span>{tr("Routine löschen?")}</span>
                <span>{tr("Alle offenen Fragen aus ihren Läufen gelten damit als abgelehnt.")}</span>
                <div>
                  <button type="button" className="primary" onClick={() => action(async () => { await api(base, undefined, "DELETE"); await reload(); onBack(); })}>{tr("Löschen")}</button>
                  <button type="button" className="secondary" onClick={() => setConfirming("")}>{tr("Abbrechen")}</button>
                </div>
              </div>
              : <button type="button" className="secondary" disabled={!routine.can_write} onClick={() => setConfirming("delete")}><Trash2 size={16} />{tr("Routine löschen")}</button>}
          </section>
        </aside>
      </div>
    </section>
  );
}
