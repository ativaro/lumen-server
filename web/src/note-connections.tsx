import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

export function NoteConnections({ id, revision }: {id: string; revision: number}) {
  const [rows, setRows] = useState<{id: string; title: string}[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController(); setRows([]); setError("");
    api<{id: string; title: string}[]>(`/documents/${id}/connections`, undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setRows(value); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [id, revision]);
  if (error) return <p className="error" role="alert">{error}</p>;
  if (!rows.length) return null;
  return <section aria-label={tr("Das gehört zusammen")}><h3>{tr("Das gehört zusammen")}</h3>
    <div className="inline-actions">{rows.map(row => <a key={row.id} href={"/?document="+row.id}>{row.title}</a>)}</div>
    <small>{tr("Verknüpfungen, keine Kopien. Die Freigaben der Originale bleiben unverändert.")}</small></section>;
}

type SystemNote = {id: string; name: string; tasks: {id: string; name: string; state: "approved" | "changed" | "draft"}[]};
const taskStates = {approved: "freigegeben", changed: "geändert", draft: "Entwurf"};

/** On the note of a system: the system and its tasks in the Infrastructure app, read from there and never part of the
 *  text. The server answers only to who sees them in the app. */
export function SystemTasks({ id, revision }: {id: string; revision: number}) {
  const [system, setSystem] = useState<SystemNote | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<SystemNote | null>(`/documents/${id}/system`, undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setSystem(value); })
      .catch(() => {});
    return () => controller.abort();
  }, [id, revision]);
  if (!system) return null;
  const app = "/?app=infrastructure&system=" + system.id;
  return <section className="knowledge-system" aria-label={tr("Aufgaben")}><h3>{tr("Aufgaben")}</h3>
    {system.tasks.length > 0 && <ul>{system.tasks.map(task => <li key={task.id}><a href={app + "&note=" + task.id}>{task.name}</a> <small>{tr(taskStates[task.state])}</small></li>)}</ul>}
    <a href={app}>{tr("System in der Infrastruktur ansehen")}</a></section>;
}
