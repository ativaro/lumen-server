import { useEffect, useState } from "react";
import { Check, CircleAlert, LoaderCircle, Wrench } from "lucide-react";
import { api, states, Task, type SourceItem, type TaskSources } from "./api";
import { locale, tr } from "./i18n";
import "./tool-activity.css";

const names: Record<string, string> = {
  lumen_code_files:"Projektdateien prüfen", lumen_code_file_read:"Code lesen", lumen_code_file_write:"Prüffassung schreiben",
  lumen_code_file_replace:"Textstelle ändern", lumen_code_file_delete:"Datei aus Prüffassung entfernen", lumen_code_diff:"Änderungen vergleichen",
  lumen_notes_search: "Notizen und Projekte suchen", lumen_notes_read: "Notiz lesen",
  lumen_memory_read: "Erinnerung öffnen", lumen_memory_forget: "Vergessen vorbereiten",
  lumen_memory_list: "Erinnerungen lesen", lumen_notes_propose_edit: "Notizänderung vorbereiten", lumen_notes_propose_connections: "Zusammenhänge vorschlagen",
  lumen_memory_propose: "Erinnerung vorschlagen", lumen_files_search: "Dateien suchen",
  lumen_files_read: "Anhang lesen", lumen_files_versions: "Dateiversionen prüfen",
  lumen_tasks_list: "Aufträge prüfen", lumen_conversation_read: "Gespräche durchsuchen und lesen", lumen_project_read: "Projekt lesen",
  lumen_project_create_item: "Projektentwurf anlegen", lumen_routines_list: "Routinen prüfen",
  lumen_routine_preview: "Zeitplan prüfen", lumen_routine_prepare: "Routine vorbereiten", lumen_wake: "Wecken setzen", lumen_subtask: "Teilauftrag übergeben",
  lumen_computer_run: "Befehl auf Lumens Rechner ausführen", lumen_computer_status: "Befehl auf Lumens Rechner prüfen", lumen_computer_stop: "Befehl auf Lumens Rechner beenden", lumen_files_transfer: "Datei übertragen",
  lumen_routine_history: "Routineverlauf prüfen", lumen_system_status: "Serverstatus prüfen", lumen_about: "Über Lumen nachschlagen", lumen_bookmarks_read: "Bookmarks lesen", lumen_bookmarks_save: "Bookmarks speichern",
  lumen_devices_list: "Geräte prüfen", lumen_desktop_wake: "Gerät aufwecken",
  lumen_backups_status: "Sicherungen prüfen", lumen_vault_status: "Tresorabgleich prüfen",
  lumen_household_list: "Haushalt lesen", lumen_storage_usage: "Speicherbelegung prüfen",
  lumen_infrastructure_read: "Infrastruktur lesen", lumen_infrastructure_record: "Ergebnis festhalten", lumen_infrastructure_inventory: "Bestand festhalten", lumen_infrastructure_measure: "Messwerte einrichten", lumen_infrastructure_plan: "Upgrade-Plan vorlegen", lumen_infrastructure_run: "Lesenden Befehl oder Aufruf am System ausführen", lumen_infrastructure_propose: "Änderung vorschlagen",
  lumen_inbox_contacts:"Kontakte suchen",lumen_inbox_contact_save:"Kontakt speichern",lumen_inbox_contact_archive:"Kontakt-Papierkorb ändern",
  lumen_inbox_accounts: "Mailkonten prüfen", lumen_calendar_accounts: "Kalenderkonten prüfen",
  lumen_media_list: "Aufnahmen suchen", lumen_inbox_draft: "Mailentwurf vorbereiten",
  lumen_calendars_list: "Kalender suchen", lumen_calendar_propose: "Termin vorschlagen",
  lumen_chat_read: "Chats lesen", lumen_chat_write: "Chatnachricht vorbereiten",
  lumen_vault_entries: "Tresoreinträge prüfen", lumen_vault_mcp_propose: "Dienstverbindung anfragen",
  lumen_vault_mcp_status: "Dienstfreigabe prüfen", lumen_web_search: "Im Web suchen", lumen_files_describe: "Bild auswerten", lumen_project_source_describe: "Projektbild auswerten", lumen_web_read: "Webseite lesen", lumen_wait: "Wartezeit ausführen",
  skill: "Anleitung verwenden", read:"Datei lesen", write:"Datei schreiben", edit:"Datei bearbeiten", apply_patch:"Änderungen anwenden", glob:"Dateien finden", grep:"Im Code suchen", bash:"Befehl ausführen", task:"Teilauftrag ausführen", webfetch:"Webseite lesen", websearch:"Im Web suchen",
};
type Step = { id: string; name: string; state: string; error: string | null; source?: string; uncertain?: boolean; created?: string | null; finished?: string | null };
export function toolLabel(name: string) {
  if (names[name]) return tr(names[name]);
  const remote = /^m_[a-f0-9]{12}_([A-Za-z0-9_.-]{1,160})$/.exec(name);
  return remote ? `${tr("Dienstwerkzeug")}: ${remote[1].replaceAll("_", " ")}` : tr("Serverwerkzeug");
}
const sourceKinds: Record<string, string> = {
  note: "Notiz", memory: "Erinnerung", project: "Projekt", file: "Datei", conversation: "Gespräch",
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
    let fetching = false;
    setRows([]);
    setError("");
    const load = async () => {
      if (fetching) return;
      fetching = true;
      try {
        const next = await api<Step[]>(tools ?? "/tasks/" + task.id + "/tools", undefined, undefined, controller.signal);
        if (!controller.signal.aborted) { setRows(next); setError(""); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    };
    void load();
    const timer = task.state === "running" || task.waits_for_part ? window.setInterval(load, 1500) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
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
  const failed = rows.filter(row => row.state === "failed" && !row.uncertain).length;
  const uncertain = rows.filter(row => row.uncertain).length;
  return <details className="tool-activity" open={expanded || undefined}>
    <summary><Wrench size={15} aria-hidden="true" />{tr("Belege und Laufzeitmeldungen")}{rows.length > 0 && <> · {rows.length}</>}
      <span role="status">{current ? current.state === "queued" ? tr("Werkzeugaufruf wird vorbereitet") : toolLabel(current.name) : tr(active ? "Lumen arbeitet" : "Ausführung ansehen")}
        {failed > 0 && <> · {tr("Fehler prüfen")}: {failed}</>}</span>
      {uncertain > 0 && <span role="status">{tr("Ergebnis unklar")}: {uncertain}</span>}
    </summary>
    {unavailable}
    {task.delegated_by && <Sources record={task.quellen} />}
    {!!task.parts?.length && <ul className="tool-parts" aria-label={tr("Teilaufträge")}>
      {task.parts.map(part => <li key={part.id}>
        <strong>{part.title}</strong><small>{tr(states[part.state] ?? part.state)}</small>
        {openPart && <button className="text-button" onClick={() => openPart(part.id)}>{tr("Teilauftrag öffnen")}</button>}
        <Sources record={part.quellen} />
      </li>)}
    </ul>}
    <ol aria-label={tr("Werkzeugverlauf")}>
      {[...groups].map(([name, steps]) => {
        const completed = steps.filter(row => row.state === "completed" && row.source !== "engine").length;
        const reported = steps.filter(row => row.state === "completed" && row.source === "engine").length;
        const unclear = steps.filter(row => row.uncertain).length;
        const failures = steps.filter(row => row.state === "failed" && !row.uncertain).length;
        const queued = steps.filter(row => row.state === "queued").length;
        const pending = steps.length - completed - reported - failures - unclear;
        const working = active && pending > 0;
        const Icon = working ? LoaderCircle : failures || pending || unclear ? CircleAlert : Check;
        const statuses = [
          completed ? `${tr("Ausgeführt")}: ${completed}` : "",
          reported ? `${tr("Von der Engine gemeldet")}: ${reported}` : "",
          unclear ? `${tr("Ergebnis unklar")}: ${unclear}` : "",
          failures ? `${tr("Fehlgeschlagen")}: ${failures}` : "",
          working && queued ? `${tr("Wird vorbereitet")}: ${queued}` : "",
          pending - (working ? queued : 0) ? `${tr(working ? "Lumen arbeitet" : "Ergebnis prüfen")}: ${pending - (working ? queued : 0)}` : "",
        ].filter(Boolean).join(" · ");
        const errors = [...new Set(steps.map(row => row.error).filter((error): error is string => !!error))];
        return <li key={name}><Icon size={16} className={working ? "spin" : ""} aria-hidden="true" />
          <div><strong>{toolLabel(name)}</strong><small>{statuses}</small>
            <details className="tool-evidence"><summary>{tr("Ausführungsbelege")}</summary><ul>
              {steps.map(step => <li key={step.id}>
                <span>{tr(step.source === "engine" ? "Laufzeitmeldung" : "Serverbeleg")} · {tr(step.uncertain ? "Ergebnis unklar" : step.state === "completed" ? "Werkzeug abgeschlossen" : step.state === "failed" ? "Fehlgeschlagen" : active ? step.state === "queued" ? "Wird vorbereitet" : "Lumen arbeitet" : "Ergebnis prüfen")}</span>
                {step.created && <time dateTime={step.created}>{new Date(step.created).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>}
              </li>)}
            </ul></details>
            {errors.map(error => <p key={error} role="status">{tr(error)}</p>)}</div></li>;
      })}
    </ol>
    <p className="tool-activity-note">{tr("Werkzeugstatus und Ausführungsbelege. Das Gesamtergebnis steht im Gespräch.")}</p>
  </details>;
}
