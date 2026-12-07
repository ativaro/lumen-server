import { useEffect, useId, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Choice = { id: string; title: string; role?: string; archived: boolean };
export type MCPContext = "projects" | "code" | "routines";
export const grantLabels = { projects: "Projektfreigaben", code: "Codefreigaben", routines: "Hintergrundfreigaben" } as const;
const descriptions = {
  projects: "Nur deine Gespräche in den ausgewählten Projekten dürfen diesen Dienst verwenden. Andere Projektmitglieder erhalten keinen Zugriff auf deinen Dienstzugang.",
  code: "Nur die ausgewählten eigenen Code-Projekte dürfen diesen Dienst im Modus Bauen verwenden. Planen erhält keinen externen Dienstzugriff. Zugangsdaten bleiben im Connector.",
  routines: "Die ausgewählten eigenen KI-Routinen dürfen diesen Dienst auch ohne offenes Gespräch verwenden. Hier stehen Routinen ohne bereits festgelegte Dienstquellen.",
} as const;

export function MCPContextGrants({ kind, selected, vault, busy, onSave, onClose }: {
  kind: MCPContext; selected: string[]; vault: boolean; busy: boolean;
  onSave: (ids: string[]) => Promise<void>; onClose: () => void;
}) {
  const id = useId();
  const [chosen, setChosen] = useState(() => new Set(selected));
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [rows, setRows] = useState<Choice[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [consent, setConsent] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError("");
    const timer = setTimeout(() => {
      const search = `query=${encodeURIComponent(query)}&offset=${offset}`;
      const path = kind === "projects" ? `/project-collections?${search}` : kind === "code" ? `/code-library?kind=code&${search}` : "/routines";
      void api<{ items: Choice[]; next_offset?: number | null; next?: number | null } | {id:string; name:string; kind:string; service_refs:unknown[]}[]>(path, undefined, undefined, controller.signal)
        .then(page => {
          if (controller.signal.aborted) return;
          if (Array.isArray(page)) {
            setRows(page.filter(row => row.kind === "assistant" && !row.service_refs.length && row.name.toLocaleLowerCase().includes(query.toLocaleLowerCase()))
              .map(row => ({id:row.id, title:row.name, role:"manager", archived:false})));
            setNext(null);
          } else {
            setRows(previous => offset ? [...previous, ...page.items] : page.items);
            setNext(page.next_offset ?? page.next ?? null);
          }
        }).catch(cause => { if (!controller.signal.aborted) setError(String(cause)); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 200);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [query, offset, kind]);
  const changed = chosen.size !== selected.length || selected.some(value => !chosen.has(value));
  const available = rows.filter(row => !row.archived && (kind !== "projects" || ["manager", "editor"].includes(row.role ?? "")));
  return <form className="service-form remote-mcp-contexts" aria-labelledby={id} onSubmit={event => {
    event.preventDefault();
    if (busy || !changed || (chosen.size > 0 && !consent)) return;
    void onSave([...chosen]).catch(cause => setError(String(cause)));
  }}>
    <h4 id={id}>{tr(grantLabels[kind])}</h4>
    <p>{tr(descriptions[kind])}</p>
    <label>{tr(kind === "projects" ? "Projekte suchen" : kind === "code" ? "Code-Projekte suchen" : "Routinen suchen")}<input type="search" value={query} maxLength={200} disabled={busy}
      onChange={event => { setQuery(event.target.value); setOffset(0); }} /></label>
    <div className="remote-mcp-context-list" aria-busy={loading}>
      {available.map(row => <label className="checkbox-label" key={row.id}>
        <input type="checkbox" checked={chosen.has(row.id)} disabled={busy} onChange={event => {
          const checked = event.target.checked;
          setChosen(previous => { const value = new Set(previous); if (checked) value.add(row.id); else value.delete(row.id); return value; });
        }} />{row.title}
      </label>)}
      {loading && <p role="status">{tr("Einträge werden geladen …")}</p>}
      {!loading && !error && !available.length && <p className="muted">{tr("Keine passenden Einträge in dieser Auswahl.")}</p>}
    </div>
    {next !== null && <button type="button" className="secondary" disabled={busy || loading} onClick={() => setOffset(next)}>{tr("Weitere Einträge laden")}</button>}
    <div className="remote-mcp-context-selection"><span>{chosen.size} {tr("ausgewählt")}</span>
      {chosen.size > 0 && <button type="button" className="secondary" disabled={busy} onClick={() => setChosen(new Set())}>{tr("Freigaben entfernen")}</button>}
    </div>
    {chosen.size > 0 && <label className="checkbox-label"><input type="checkbox" required checked={consent} disabled={busy}
      onChange={event => setConsent(event.target.checked)} />{tr(kind === "routines"
        ? "Ich erlaube den ausgewählten Routinen die lesenden Werkzeuge dieses Dienstes im Hintergrund. Eine Änderung führt eine Routine nicht selbst aus; sie schlägt sie dir vor."
        : "Ich erlaube alle Werkzeuge dieses Dienstes in der gewählten Auswahl, einschließlich Änderungen auf meinen Auftrag hin.")}</label>}
    <p className="muted">{tr("Änderungen beenden den Dienstzugriff laufender Aufträge. Persönliche Gespräche behalten ihre getrennte Freigabe.")}
      {vault && <> {tr("Bei Lumen Vault ist danach eine erneute Sitzungsfreigabe im Tresor nötig.")}</>}</p>
    {vault && kind === "routines" && <p className="muted">{tr("Routinen können diesen Vault-Zugang nur während der gültigen Sitzungsfreigabe nutzen. Nach Ablauf stoppt der Dienstzugriff; es erfolgt keine automatische Entsperrung.")}</p>}
    {error && <p role="alert">{error}</p>}
    <div className="actions">
      <button className="primary" disabled={busy || loading || !changed || (chosen.size > 0 && !consent)}>{tr("Freigaben speichern")}</button>
      <button type="button" className="secondary" disabled={busy} onClick={onClose}>{tr("Abbrechen")}</button>
    </div>
  </form>;
}
