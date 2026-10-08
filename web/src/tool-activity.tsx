import { useEffect, useState } from "react";
import { Check, CircleAlert, LoaderCircle, Wrench } from "lucide-react";
import { api, Task } from "./api";
import { tr } from "./i18n";
import "./tool-activity.css";

const names: Record<string, string> = {
  lumen_notes_search: "Notizen suchen", lumen_notes_read: "Notiz lesen",
  lumen_memory_read: "Erinnerung öffnen", lumen_memory_forget: "Vergessen vorbereiten",
  lumen_memory_list: "Erinnerungen lesen", lumen_notes_propose_edit: "Notizänderung vorbereiten",
  lumen_memory_propose: "Erinnerung vorschlagen", lumen_files_search: "Dateien suchen",
  lumen_files_read: "Anhang lesen", lumen_files_versions: "Dateiversionen prüfen",
  lumen_tasks_list: "Aufträge prüfen", lumen_project_read: "Projekt lesen",
  lumen_project_create_item: "Projektentwurf anlegen", lumen_routines_list: "Routinen prüfen",
  lumen_routine_preview: "Zeitplan prüfen", lumen_routine_prepare: "Routine vorbereiten",
  lumen_routine_history: "Routineverlauf prüfen", lumen_system_status: "Serverstatus prüfen",
  lumen_devices_list: "Geräte prüfen", lumen_desktop_check: "Desktopprüfung anfragen",
  lumen_desktop_result: "Desktop-Ergebnis lesen", lumen_desktop_wake: "Gerät aufwecken",
  lumen_backups_status: "Sicherungen prüfen", lumen_vault_status: "Tresorabgleich prüfen",
  lumen_household_list: "Haushalt lesen", lumen_storage_usage: "Speicherbelegung prüfen",
  lumen_inbox_accounts: "Mailkonten prüfen", lumen_calendar_accounts: "Kalenderkonten prüfen",
  lumen_media_list: "Aufnahmen suchen", lumen_inbox_draft: "Mailentwurf vorbereiten",
  lumen_calendars_list: "Kalender suchen", lumen_calendar_propose: "Termin vorschlagen",
};
type Step = { id: string; name: string; state: string; error: string | null };
export function ToolActivity({ task }: { task: Task }) {
  const [rows, setRows] = useState<Step[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let fetching = false;
    setError("");
    const load = async () => {
      if (fetching) return;
      fetching = true;
      try {
        const next = await api<Step[]>("/tasks/" + task.id + "/tools", undefined, undefined, controller.signal);
        if (!controller.signal.aborted) { setRows(next); setError(""); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    };
    void load();
    const timer = task.state === "running" ? window.setInterval(load, 1500) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [task.id, task.state]);
  if (error) return <p className="muted" role="status">{tr("Werkzeugverlauf nicht verfügbar")}: {error}</p>;
  if (!rows.length) return null;
  const active = task.state === "running";
  return <details className="tool-activity">
    <summary><Wrench size={15} aria-hidden="true" />{tr("Werkzeuge")} · {rows.length}
      <span>{tr(rows.some(r => r.state === "failed") ? "Fehler prüfen" : active ? "Lumen arbeitet" : "Ausführung ansehen")}</span>
    </summary>
    <ol aria-label={tr("Werkzeugverlauf")}>
      {rows.map(row => {
        const working = active && row.state === "started";
        const Icon = row.state === "completed" ? Check : working ? LoaderCircle : CircleAlert;
        const status = row.state === "completed" ? "Ausgeführt" : row.state === "failed" ? "Fehlgeschlagen" : working ? "Lumen arbeitet" : "Ergebnis prüfen";
        return <li key={row.id}><Icon size={16} className={working ? "spin" : ""} aria-hidden="true" />
          <div><strong>{tr(names[row.name] || "Serverwerkzeug")}</strong><small>{tr(status)}</small>
            {row.error && <p role="status">{tr(row.error)}</p>}</div></li>;
      })}
    </ol>
  </details>;
}
