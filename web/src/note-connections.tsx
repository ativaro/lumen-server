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
