import { useEffect, useState, type ReactNode } from "react";
import { BookOpen } from "lucide-react";
import { api, type Task } from "./api";
import { tr } from "./i18n";

type Source = { id: string; title: string; kind: string; state: string };
type Memory = { id: string; title: string; revision: number; undo?: string };
type Sources = { items: Source[]; unavailable: number; remembered?: Memory[] };

function Remembered({ entry, writable, refresh }: { entry: Memory; writable: boolean; refresh: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const undo = async () => {
    setBusy(true);
    setError("");
    try {
      if (entry.undo) await api("/proposals/" + entry.undo + "/undo", {});
      else if (entry.revision === 1) await api("/documents/" + entry.id + "?revision=1", undefined, "DELETE");
      refresh();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  return <div className="conversation-memory">
    <a href={"?app=memory&document=" + encodeURIComponent(entry.id)}>{tr("Gemerkt:")} {entry.title}</a>
    {writable && (entry.undo || entry.revision === 1) && <button className="text-button" disabled={busy} onClick={undo}>{tr("Zurücknehmen")}</button>}
    {error && <span className="error" role="alert">{error}</span>}
  </div>;
}

export function MemorySources({ task, navigation = true, writable = false, children }: {
  task: Task; navigation?: boolean; writable?: boolean; children?: ReactNode;
}) {
  const [value, setValue] = useState<Sources | null>(null);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setValue(null);setError("");
    api<Sources>("/tasks/"+task.id+"/sources", undefined, undefined, controller.signal)
      .then(next => { if (!controller.signal.aborted) setValue(next); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [task.id, task.state, Boolean(task.result), reload]);
  const sources = error ? <p className="muted" role="status">{tr("Kontextquellen nicht verfügbar")}: {error}</p>
    : value && (!!value.items.length || !!value.unavailable) && <details className="tool-activity memory-sources">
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
  if (!children) return sources;
  return <>
    <details className="conversation-materials">{children}{sources}</details>
    {value?.remembered?.map(entry => <Remembered key={entry.id} entry={entry} writable={writable}
      refresh={() => setReload(n => n + 1)}/>)}
  </>;
}
