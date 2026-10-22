import { useEffect, useState } from "react";
import { Cable, Plus } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import "./remote-mcp.css";

type Connection = {
  id: string;
  revision: number;
  title: string;
  origin: string;
  enabled: boolean;
  has_headers: boolean;
  allow_plaintext: boolean;
  allow_tools: boolean;
  target_approval_required: boolean;
};
type Action = (fn: () => Promise<unknown>) => Promise<void>;

export function RemoteMCP({ action, refreshKey = 0 }: { action: Action; refreshKey?: number }) {
  const [items, setItems] = useState<Connection[]>([]);
  const [editor, setEditor] = useState<Connection | "new" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const refresh = async () => {
    setItems(await api<Connection[]>("/services/mcp"));
    setLoaded(true);
  };
  useEffect(() => { void action(refresh); }, [refreshKey]);
  const run = async (fn: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action(async () => { await fn(); await refresh(); });
    } finally { setBusy(false); }
  };
  const current = editor && editor !== "new" ? editor : null;
  return <section className="remote-mcp" aria-labelledby="remote-mcp-heading">
    <div className="section-heading">
      <div>
        <h3 id="remote-mcp-heading"><Cable size={18} /> {tr("Remote-MCP-Verbindungen")}</h3>
        <p>{tr("Verbinde einen Dienst, dessen Werkzeuge Lumen für deine persönlichen Aufträge verwenden darf.")}</p>
      </div>
      <button className="secondary" disabled={busy || editor !== null} onClick={() => setEditor("new")}>
        <Plus size={16} /> {tr("Verbindung hinzufügen")}
      </button>
    </div>
    <p className="muted">{tr("Die Freigabe gilt dauerhaft für alle Werkzeuge des Dienstes, einschließlich Änderungen auf deinen Auftrag hin. Projekte und Lernsitzungen erhalten diesen Zugriff nicht. Endpunkt und Header bleiben geheim; die Serververwaltung kann sie entschlüsseln.")}</p>
    {loaded && !items.length && <p className="muted">{tr("Noch keine Remote-MCP-Verbindungen freigegeben.")}</p>}
    {items.map(item => <div className="list-row" key={item.id}>
      <Cable size={18} aria-hidden="true" />
      <span><strong>{item.title}</strong><small>{item.origin}</small>
        <small>{tr(item.enabled ? "Werkzeugzugriff aktiviert" : "Werkzeugzugriff deaktiviert")}
          {item.has_headers && <> · {tr("Authentifizierungsheader hinterlegt")}</>}
          {item.target_approval_required && <> · {tr("Zielzulassung erforderlich")}</>}
        </small>
      </span>
      <div className="remote-mcp-actions"><button className="secondary" disabled={busy || editor !== null} onClick={() => setEditor(item)}>{tr("Bearbeiten")}</button>
      <button className="danger" disabled={busy || editor !== null} onClick={() => {
        if (window.confirm(tr("Diese Remote-MCP-Verbindung widerrufen? Laufende Aufträge verlieren den Zugriff.")))
          void run(() => api("/services/" + item.id, undefined, "DELETE"));
      }}>{tr("Widerrufen")}</button></div>
    </div>)}
    {editor !== null && <form className="service-form" key={current?.id ?? "new"} onSubmit={event => {
      event.preventDefault();
      const form = event.currentTarget;
      const data = new FormData(form);
      const url = String(data.get("endpoint") ?? "");
      const rawHeaders = String(data.get("headers") ?? "");
      // Never retain credential inputs in React state, browser storage, or the DOM after submission.
      form.querySelectorAll<HTMLInputElement>('input[type="password"]').forEach(input => { input.value = ""; });
      let headers: Record<string, string> | undefined;
      try {
        if (data.has("clear_headers")) headers = {};
        else if (rawHeaders) {
          const value: unknown = JSON.parse(rawHeaders);
          if (!value || typeof value !== "object" || Array.isArray(value)
            || Object.values(value).some(v => typeof v !== "string")) throw new Error();
          headers = value as Record<string, string>;
        }
      } catch {
        setError(tr("Bitte Header als JSON-Objekt mit Textwerten eingeben. Zugangswerte wurden aus dem Formular entfernt."));
        return;
      }
      void run(async () => {
        await api("/services/mcp", {
          id: current?.id ?? crypto.randomUUID(), revision: current?.revision ?? 0,
          title: String(data.get("title") ?? ""),
          ...(url ? { url } : {}), ...(headers !== undefined ? { headers } : {}),
          enabled: data.has("enabled"), allow_tools: data.has("allow_tools"),
          allow_plaintext: data.has("allow_plaintext"),
        });
        setEditor(null);
      });
    }}>
      <h4>{tr(current ? "Remote-MCP-Verbindung bearbeiten" : "Remote-MCP-Verbindung hinzufügen")}</h4>
      <label>{tr("Name")}<input name="title" required maxLength={100} defaultValue={current?.title ?? ""} autoComplete="off" disabled={busy} /></label>
      <label>{tr("Geheimer Endpunkt")}<input name="endpoint" type="password" required={!current} maxLength={4096} autoComplete="new-password" spellCheck={false} disabled={busy}
        placeholder={tr(current ? "Leer lassen, um den hinterlegten Endpunkt zu behalten" : "Vollständige HTTPS-Adresse des Remote-MCP-Dienstes")} /></label>
      <label>{tr("Geheime Authentifizierungsheader (JSON, optional)")}<input name="headers" type="password" maxLength={66000} autoComplete="new-password" spellCheck={false} disabled={busy}
        placeholder={tr(current ? "Leer lassen, um hinterlegte Header zu behalten" : "Optionales JSON-Objekt mit Headernamen und Werten")} /></label>
      {current?.has_headers && <label className="checkbox-label"><input name="clear_headers" type="checkbox" disabled={busy} />{tr("Hinterlegte Header entfernen")}</label>}
      <p className="muted">{tr("Das Dienstziel muss von der Serververwaltung zugelassen sein. Es werden nur Remote-Verbindungen unterstützt; lokale Programme werden nicht gestartet.")}</p>
      <label className="checkbox-label"><input name="allow_plaintext" type="checkbox" defaultChecked={current?.allow_plaintext ?? false} disabled={busy} />{tr("HTTP ohne Transportverschlüsselung ausdrücklich erlauben; Endpunkt, Header und Dienstinhalte können mitgelesen werden.")}</label>
      <label className="checkbox-label"><input name="enabled" type="checkbox" defaultChecked={current?.enabled ?? true} disabled={busy} />{tr("Werkzeugzugriff aktivieren")}</label>
      <label className="checkbox-label"><input name="allow_tools" type="checkbox" required disabled={busy} />{tr("Ich erlaube Lumen dauerhaft, alle Werkzeuge dieses Dienstes für meine persönlichen Aufträge zu verwenden, einschließlich Änderungen.")}</label>
      {error && <p role="alert">{error}</p>}
      <div className="actions">
        <button className="primary" disabled={busy}>{tr("Verbindung speichern")}</button>
        <button className="secondary" type="button" disabled={busy} onClick={() => { setEditor(null); setError(""); }}>{tr("Abbrechen")}</button>
      </div>
    </form>}
  </section>;
}
