import { useEffect, useState } from "react";
import { ArrowLeft, Copy, Trash2 } from "lucide-react";
import { api, states } from "./api";
import { tr } from "./i18n";
import { eventOutcomes, isEvent, startLabel, type Action, type Routine } from "./routines";

type Event = { id: number; at: string; event: string; outcome: string; data: unknown; task_state: string | null; task_error: string | null };
type Run = { id: string; state: string; error: string | null; created: string; artifact_id: string | null };
type Finding = { key: string; title: string; detail: string; due: string | null };
const ran = (event: Event) => event.outcome === "started" || event.outcome === "duplicate";

/** One routine: what it received and did, its instruction, and for an event routine its connection. */
export function RoutineDetail({ routine, action, reload, openCode, onBack, onEdit }: {
  routine: Routine; action: Action; reload: () => Promise<void>; openCode?: (id: string) => void; onBack: () => void; onEdit: () => void;
}) {
  const event = isEvent(routine);
  const [events, setEvents] = useState<Event[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [budget, setBudget] = useState<{ remaining: number; limit: number } | null>(null);
  const [filter, setFilter] = useState<"all" | "ran" | "refused">("all");
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [confirming, setConfirming] = useState<"" | "renew" | "revoke" | "delete">("");
  const [secret, setSecret] = useState("");
  const [copied, setCopied] = useState(false);
  const base = "/routines/" + routine.id;
  const address = `${location.origin}/api/routine-events/${routine.id}`;
  const refresh = async () => {
    const [history, found, received] = await Promise.all([
      api<Run[]>(base + "/history"), api<Finding[]>(base + "/findings"), event ? api<Event[]>(base + "/events") : Promise.resolve([]),
    ]);
    setRuns(history); setFindings(found); setEvents(received);
  };
  useEffect(() => {
    void action(refresh);
    api<{ remaining: number; limit: number }>("/automation-budget").then(setBudget, () => setBudget(null));
    if (!event) return;
    const timer = setInterval(() => void refresh().catch(() => undefined), 5000);
    return () => clearInterval(timer);
  }, [routine.id]);

  const [start, startDetail] = startLabel(routine);
  const waiting = event && !routine.event_key;
  const today = events.filter(row => new Date(row.at).toDateString() === new Date().toDateString());
  const shown = events.filter(row => filter === "all" || ran(row) === (filter === "ran"));
  const mutate = (work: () => Promise<unknown>) => action(async () => { await work(); await reload(); await refresh(); });
  const coded = !!routine.code_plan?.steps;
  return (
    <section className="routine-detail" aria-labelledby="routine-detail-title">
      <header>
        <div>
          <button type="button" className="text-button" onClick={onBack}><ArrowLeft size={16} />{tr("Zurück zu den Routinen")}</button>
          <h1 id="routine-detail-title">{routine.name}</h1>
          <p role="status"><span className="routine-status" data-on={routine.enabled && !waiting}>
            {tr(waiting ? "Nicht verbunden: ohne Schlüssel kommt kein Ereignis an" : !routine.enabled ? (event ? "Pausiert · Ereignisse werden abgelehnt" : "Pausiert")
              : event ? "Aktiv · wartet auf das nächste Ereignis" : "Aktiv")}</span>
            {!event && routine.enabled && routine.next_run ? " · " + tr("Nächster Lauf: ") + new Date(routine.next_run).toLocaleString() : ""}</p>
          {routine.project_error && <p role="status">{tr(routine.project_error)}</p>}
        </div>
        <div className="routine-detail-actions">
          <button type="button" className="secondary" disabled={!routine.can_write}
            onClick={() => mutate(() => api(base, { enabled: !routine.enabled, revision: routine.revision }, "PATCH"))}>{tr(routine.enabled ? "Pausieren" : "Aktivieren")}</button>
          {coded
            ? <button type="button" className="secondary" disabled={!routine.code_entry_id} onClick={() => routine.code_entry_id && openCode?.(routine.code_entry_id)}>{tr("In Code öffnen")}</button>
            : <button type="button" className="secondary" disabled={!routine.can_write} onClick={onEdit}>{tr("Bearbeiten")}</button>}
          {event && <button type="button" className="primary" disabled={!routine.can_write || !routine.enabled}
            onClick={() => mutate(() => api(base + "/event-test", { revision: routine.revision }, "POST"))}>{tr("Routine jetzt einmal ausführen")}</button>}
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
                      <time dateTime={row.at}>{new Date(row.at).toLocaleString()}</time>
                      <span>
                        <strong>{tr(eventOutcomes[row.outcome] || row.outcome)}{row.task_state ? " · " + tr(states[row.task_state] || row.task_state) : ""}</strong>
                        {row.task_error && <small>{row.task_error}</small>}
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
            {findings.map(finding => (
              <article className="routine-finding" key={finding.key}>
                <h3>{finding.title}</h3><p>{finding.detail}</p>
                {finding.due && <small>{tr("Fällig:")} {new Date(finding.due).toLocaleString()}</small>}
              </article>
            ))}
            <div className="routine-events">
              {runs.map(run => (
                <article key={run.id}><div>
                  <time dateTime={run.created}>{new Date(run.created).toLocaleString()}</time>
                  <span><strong>{tr(states[run.state] || run.state)}</strong>{run.error && <small>{run.error}</small>}</span>
                  {run.artifact_id && <a href={"/api/files/" + run.artifact_id + "/content"}>{tr("Ergebnis")}</a>}
                </div></article>
              ))}
              {runs.length === 0 && <p role="status" className="muted">{tr("Noch keine Ausführung.")}</p>}
            </div>
          </section>
        </div>

        <aside>
          <section aria-labelledby="routine-task-title">
            <h2 id="routine-task-title" className="eyebrow">{tr("ANWEISUNG")}</h2>
            <p>{routine.prompt || routine.name}</p>
            <p className="muted">{start} · {startDetail}. {routine.quiet_start === routine.quiet_end ? tr("Keine Ruhezeit.") : tr("Ruhezeit") + " " + routine.quiet_start + "–" + routine.quiet_end + " " + tr("Uhr") + "."}</p>
          </section>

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
              {budget && routine.kind === "assistant" && <p className="muted">{tr("Noch")} {budget.remaining} {tr("von")} {budget.limit} {tr("automatischen KI-Läufen frei.")}</p>}
            </section>
          )}

          <section aria-labelledby="routine-remove-title">
            <h2 id="routine-remove-title" className="eyebrow">{tr("ENTFERNEN")}</h2>
            {confirming === "delete"
              ? <div role="alertdialog" aria-label={tr("Bestätigung")} className="routine-confirm">
                <span>{tr("Routine löschen?")}</span>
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
