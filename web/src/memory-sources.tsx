import { useEffect, useState } from "react";
import { BookOpen } from "lucide-react";
import { api, type Task } from "./api";
import { tr } from "./i18n";

type Source = { id: string; title: string; kind: string; state: string };
export function MemorySources({ task, navigation = true }: { task: Task; navigation?: boolean }) {
  const [value, setValue] = useState<{ items: Source[]; unavailable: number } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setValue(null);setError("");
    api<{items:Source[];unavailable:number}>("/tasks/"+task.id+"/sources", undefined, undefined, controller.signal)
      .then(next => { if (!controller.signal.aborted) setValue(next); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [task.id, task.state, Boolean(task.result)]);
  if (error) return <p className="muted" role="status">{tr("Kontextquellen nicht verfügbar")}: {error}</p>;
  if (!value || !value.items.length && !value.unavailable) return null;
  return <details className="tool-activity memory-sources">
    <summary><BookOpen size={15} aria-hidden="true" />{tr("Kontextquellen")} · {value.items.length}</summary>
    <p className="muted">{tr("Für diese Anfrage bereitgestellte Quellen. Dies belegt nicht, welche davon die Antwort tatsächlich verwendet.")}</p>
    <ol>{value.items.map(source => <li key={source.id}><BookOpen size={16} aria-hidden="true" /><div>
      <strong>{source.title}</strong>
      <small>{tr(source.state === "changed" ? "Inzwischen geändert" : source.kind === "memory" ? "Lumen-Gedächtnis" : "Freigegebene Notiz")}</small>
      {navigation ? <a href={source.kind==='memory'?"?app=memory&document="+encodeURIComponent(source.id):"?app=note&note="+encodeURIComponent(source.id)}>{tr("Öffnen / korrigieren")}</a>
        : source.kind !== "memory" && <small>{tr("Öffne die Notiz zum Korrigieren in Lumen Notes.")}</small>}
      {source.kind === "memory" && <small>{tr("Vergessen ist im Lumen-Gedächtnis möglich.")}</small>}
    </div></li>)}</ol>
    {value.unavailable > 0 && <p className="muted">{tr("{0} Quellen nicht mehr freigegeben oder verfügbar.").replace("{0}", String(value.unavailable))}</p>}
  </details>;
}
