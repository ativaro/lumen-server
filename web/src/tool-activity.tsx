import { useEffect, useState } from "react";
import { Check, CircleAlert, LoaderCircle, Wrench } from "lucide-react";
import { api, stateLabel, Task, type SourceItem, type TaskSources } from "./api";
import { locale, tr } from "./i18n";
import { DECIDED } from "./task-steps";
import "./tool-activity.css";

/** `step`: the state of the change this call held for her yes (`acts`), where it held one: the call itself is complete then, the change not. */
/** `label`: what the person calls the tool, said by the server (`tool_contract::label`): the page keeps no table of names. */
type Step = { id: string; name: string; label: string; state: string; error: string | null; source?: string; uncertain?: boolean; step?: string | null; created?: string | null; finished?: string | null };
const sourceKinds: Record<string, string> = {
  note: "Notiz", memory: "Gedächtnis", project: "Projekt", file: "Datei", conversation: "Gespräch",
  web: "Websuche ausgeführt", system: "System abgefragt", mail: "Mail abgefragt", suche: "Suche ausgeführt",
};
function sourceLabel(item: SourceItem) {
  const parts = [tr(sourceKinds[item.kind] ?? "Quelle")];
  if (item.title) parts.push(tr("„{0}“").replace("{0}", item.title));
  if (item.revision != null) parts.push(`· ${tr("Fassung")} ${item.revision}`);
  if (item.changed) parts.push(`· ${tr("inzwischen geändert")}`);
  if (item.nachweis === "start") parts.push(tr("im Startkontext"));
  if (item.nachweis === "auszug") parts.push(tr("als Auszug im Startkontext"));
  if (item.nachweis === "werkzeug") parts.push(tr("über ein Werkzeug"));
  if (item.nachweis === "projekt") parts.push(tr("im Projekt abgerufen"));
  return parts.join(" ");
}

function Sources({ record }: { record?: TaskSources }) {
  if (!record) return <small className="part-sources">{tr("Quellenangaben nicht verfügbar")}</small>;
  const selected = record.auswahl;
  return <div className="part-sources">
    <small>{tr("Ausgewählt")} · {selected === "geerbt" ? tr("Wie im Hauptauftrag")
      : !selected ? tr("Quellenangaben nicht verfügbar")
      : selected.length ? selected.map(sourceLabel).join(" · ") : tr("Nur Auftragstext")}</small>
    {!!record.verwendet.length && <small>{tr(record.stand === "offen" ? "Bisher belegt" : "Im Lauf verwendet")} · {record.verwendet.map(sourceLabel).join(" · ")}</small>}
    {!(record.start ?? record.stand === "belegt") && <small>{tr("Übergabe nicht belegt")}</small>}
  </div>;
}

// `tools` is where the steps are read when the task is not the person's own, e.g. a run of a Bestand someone shares.
// `openPart` opens a subtask of the run where the task can be opened; without it its title and state are shown.
export function ToolActivity({ task, expanded = false, tools, openPart }: { task: Task; expanded?: boolean; tools?: string; openPart?: (id: string) => void }) {
  const [rows, setRows] = useState<Step[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let fetching = false, again = false;
    setRows([]);
    setError("");
    const load = async () => {
      if (fetching) return;
      fetching = true;
      try {
        const next = await api<Step[]>(tools ?? "/tasks/" + task.id + "/tools", undefined, undefined, controller.signal);
        if (!controller.signal.aborted) { setRows(next); setError(""); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; if (again && !controller.signal.aborted) { again = false; void load(); } }
    };
    void load();
    const timer = task.state === "running" || task.waits_for_part ? window.setInterval(load, 1500) : undefined;
    // Her yes or no to a step of this run changes what the list says of it, also when the run is long over: it reads again, as the card of the steps does (a read that is under way is followed by one more).
    const decided = () => { if (fetching) again = true; else void load(); };
    window.addEventListener(DECIDED, decided);
    return () => { controller.abort(); window.clearInterval(timer); window.removeEventListener(DECIDED, decided); };
  }, [task.id, task.state, task.generation, task.waits_for_part, tools]);
  const unavailable = error && <p className="muted" role="status">{tr("Werkzeugverlauf nicht verfügbar")}: {error}</p>;
  if (!rows.length && !task.parts?.length && !task.delegated_by) return unavailable || null;
  const active = task.state === "running";
  const groups = new Map<string, Step[]>();
  for (const row of rows) {
    const group = groups.get(row.name) ?? [];
    group.push(row);
    groups.set(row.name, group);
  }
  const current = active ? [...rows].reverse().find(row => row.state === "started" || row.state === "queued") : undefined;
  // A call that held a change counts by what became of the change, not by its own receipt.
  const unclearRow = (row: Step) => !!row.uncertain || row.step === "uncertain";
  const failedRow = (row: Step) => row.state === "failed" && !row.uncertain || row.step === "failed";
  const failed = rows.filter(row => failedRow(row) && !unclearRow(row)).length;
  const uncertain = rows.filter(unclearRow).length;
  return <details className="tool-activity" open={expanded || undefined}>
    <summary><Wrench size={15} aria-hidden="true" />{tr("Belege und Laufzeitmeldungen")}{rows.length > 0 && <> · {rows.length}</>}
      <span role="status">{current ? current.state === "queued" ? tr("Werkzeugaufruf wird vorbereitet") : tr(current.label || "Serverwerkzeug") : tr(active ? "Lumen arbeitet" : "Ausführung ansehen")}
        {failed > 0 && <> · {tr("Fehler prüfen")}: {failed}</>}</span>
      {uncertain > 0 && <span role="status">{tr("Ergebnis unklar")}: {uncertain}</span>}
    </summary>
    {unavailable}
    {task.delegated_by && <Sources record={task.quellen} />}
    {!!task.parts?.length && <ul className="tool-parts" aria-label={tr("Teilaufträge")}>
      {task.parts.map(part => <li key={part.id}>
        <strong>{part.title}</strong><small>{tr(stateLabel(part))}</small>
        {openPart && <button className="text-button" onClick={() => openPart(part.id)}>{tr("Teilauftrag öffnen")}</button>}
        <Sources record={part.quellen} />
      </li>)}
    </ul>}
    <ol aria-label={tr("Werkzeugverlauf")}>
      {[...groups].map(([name, steps]) => {
        const completed = steps.filter(row => row.state === "completed" && row.source !== "engine" && !["proposed", "allowed", "declined", "withdrawn", "expired", "failed", "uncertain", "executing", "partly"].includes(row.step ?? "")).length;
        const reported = steps.filter(row => row.state === "completed" && row.source === "engine").length;
        const waiting = steps.filter(row => row.step === "proposed").length;
        const allowed = steps.filter(row => row.step === "allowed").length;
        const declined = steps.filter(row => row.step === "declined").length;
        const withdrawn = steps.filter(row => row.step === "withdrawn").length;
        const expired = steps.filter(row => row.step === "expired").length;
        const partly = steps.filter(row => row.step === "partly").length;
        const unclear = steps.filter(unclearRow).length;
        const failures = steps.filter(row => failedRow(row) && !unclearRow(row)).length;
        const queued = steps.filter(row => row.state === "queued").length;
        const pending = steps.length - completed - reported - failures - unclear - waiting - allowed - declined - withdrawn - expired - partly;
        const working = active && pending > 0;
        const Icon = working ? LoaderCircle : failures || pending || unclear || waiting || partly ? CircleAlert : Check;
        const statuses = [
          completed ? `${tr("Ausgeführt")}: ${completed}` : "",
          allowed ? `${tr("Erlaubt")}: ${allowed}` : "",
          partly ? `${tr("Teilweise erledigt")}: ${partly}` : "",
          waiting ? `${tr("Wartet auf Erlaubnis")}: ${waiting}` : "",
          declined ? `${tr("Abgelehnt")}: ${declined}` : "",
          withdrawn ? `${tr("Zurückgezogen")}: ${withdrawn}` : "",
          expired ? `${tr("Abgelaufen")}: ${expired}` : "",
          reported ? `${tr("Von der Engine gemeldet")}: ${reported}` : "",
          unclear ? `${tr("Ergebnis unklar")}: ${unclear}` : "",
          failures ? `${tr("Fehlgeschlagen")}: ${failures}` : "",
          working && queued ? `${tr("Wird vorbereitet")}: ${queued}` : "",
          pending - (working ? queued : 0) ? `${tr(working ? "Lumen arbeitet" : "Ergebnis prüfen")}: ${pending - (working ? queued : 0)}` : "",
        ].filter(Boolean).join(" · ");
        const errors = [...new Set(steps.map(row => row.error).filter((error): error is string => !!error))];
        return <li key={name}><Icon size={16} className={working ? "spin" : ""} aria-hidden="true" />
          <div><strong>{tr(steps[0].label || "Serverwerkzeug")}</strong><small>{statuses}</small>
            <details className="tool-evidence"><summary>{tr("Ausführungsbelege")}</summary><ul>
              {steps.map(step => <li key={step.id}>
                <span>{tr(step.source === "engine" ? "Laufzeitmeldung" : "Serverbeleg")} · {tr(unclearRow(step) ? "Ergebnis unklar" : step.step === "proposed" ? "Wartet auf Erlaubnis" : step.step === "allowed" ? "Erlaubt" : step.step === "declined" ? "Abgelehnt" : step.step === "withdrawn" ? "Zurückgezogen" : step.step === "expired" ? "Abgelaufen" : step.step === "partly" ? "Teilweise erledigt" : failedRow(step) ? "Fehlgeschlagen" : step.state === "completed" ? "Werkzeug abgeschlossen" : active ? step.state === "queued" ? "Wird vorbereitet" : "Lumen arbeitet" : "Ergebnis prüfen")}</span>
                {step.created && <time dateTime={step.created}>{new Date(step.created).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>}
              </li>)}
            </ul></details>
            {errors.map(error => <p key={error} role="status">{tr(error)}</p>)}</div></li>;
      })}
    </ol>
    <p className="tool-activity-note">{tr("Werkzeugstatus und Ausführungsbelege. Das Gesamtergebnis steht im Gespräch.")}</p>
  </details>;
}
