import { useEffect, useId, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Project = { id: string; title: string; role: string; archived: boolean };

export function MCPProjectGrants({ selected, vault, busy, onSave, onClose }: {
  selected: string[]; vault: boolean; busy: boolean;
  onSave: (ids: string[]) => Promise<void>; onClose: () => void;
}) {
  const id = useId();
  const [chosen, setChosen] = useState(() => new Set(selected));
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [rows, setRows] = useState<Project[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [consent, setConsent] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError("");
    const timer = setTimeout(() => {
      void api<{ items: Project[]; next_offset: number | null }>(`/project-collections?query=${encodeURIComponent(query)}&offset=${offset}`, undefined, undefined, controller.signal)
        .then(page => {
          if (controller.signal.aborted) return;
          setRows(previous => offset ? [...previous, ...page.items] : page.items);
          setNext(page.next_offset);
        }).catch(cause => { if (!controller.signal.aborted) setError(String(cause)); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 200);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [query, offset]);
  const changed = chosen.size !== selected.length || selected.some(value => !chosen.has(value));
  const available = rows.filter(row => !row.archived && ["manager", "editor"].includes(row.role));
  return <form className="service-form remote-mcp-projects" aria-labelledby={id} onSubmit={event => {
    event.preventDefault();
    if (busy || !changed || (chosen.size > 0 && !consent)) return;
    void onSave([...chosen]).catch(cause => setError(String(cause)));
  }}>
    <h4 id={id}>{tr("Projektfreigaben")}</h4>
    <p>{tr("Nur deine Gespräche in den ausgewählten Projekten dürfen diesen Dienst verwenden. Andere Projektmitglieder erhalten keinen Zugriff auf deinen Dienstzugang.")}</p>
    <label>{tr("Projekte suchen")}<input type="search" value={query} maxLength={200} disabled={busy}
      onChange={event => { setQuery(event.target.value); setOffset(0); }} /></label>
    <div className="remote-mcp-project-list" aria-busy={loading}>
      {available.map(row => <label className="checkbox-label" key={row.id}>
        <input type="checkbox" checked={chosen.has(row.id)} disabled={busy} onChange={event => {
          const checked = event.target.checked;
          setChosen(previous => { const value = new Set(previous); if (checked) value.add(row.id); else value.delete(row.id); return value; });
        }} />{row.title}
      </label>)}
      {loading && <p role="status">{tr("Projekte werden geladen …")}</p>}
      {!loading && !error && !available.length && <p className="muted">{tr("Keine bearbeitbaren, aktiven Projekte in dieser Auswahl.")}</p>}
    </div>
    {next !== null && <button type="button" className="secondary" disabled={busy || loading} onClick={() => setOffset(next)}>{tr("Weitere Projekte laden")}</button>}
    <div className="remote-mcp-project-selection"><span>{chosen.size} {tr("ausgewählt")}</span>
      {chosen.size > 0 && <button type="button" className="secondary" disabled={busy} onClick={() => setChosen(new Set())}>{tr("Projektfreigaben entfernen")}</button>}
    </div>
    {chosen.size > 0 && <label className="checkbox-label"><input type="checkbox" required checked={consent} disabled={busy}
      onChange={event => setConsent(event.target.checked)} />{tr("Ich erlaube alle Werkzeuge dieses Dienstes in den ausgewählten Projekten, einschließlich Änderungen auf meinen Auftrag hin.")}</label>}
    <p className="muted">{tr("Änderungen beenden den Dienstzugriff laufender Aufträge. Persönliche Gespräche behalten ihre getrennte Freigabe.")}
      {vault && <> {tr("Bei Lumen Vault ist danach eine erneute Sitzungsfreigabe im Tresor nötig.")}</>}</p>
    {error && <p role="alert">{error}</p>}
    <div className="actions">
      <button className="primary" disabled={busy || loading || !changed || (chosen.size > 0 && !consent)}>{tr("Projektfreigaben speichern")}</button>
      <button type="button" className="secondary" disabled={busy} onClick={onClose}>{tr("Abbrechen")}</button>
    </div>
  </form>;
}
