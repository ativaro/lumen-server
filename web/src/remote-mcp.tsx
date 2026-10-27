import { useEffect, useRef, useState } from "react";
import { Cable, Plus } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { VaultUseRequest } from "./vault-assistant";
import { MCPProjectGrants } from "./remote-mcp-projects";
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
  credential_source?: "stored" | "vault";
  grant_expires?: string | null;
  vault_entry_title?: string;
  project_ids?: string[];
};
type Action = (fn: () => Promise<unknown>) => Promise<void>;

export function RemoteMCP({ action, refreshKey = 0 }: { action: Action; refreshKey?: number }) {
  const [items, setItems] = useState<Connection[]>([]);
  const [editor, setEditor] = useState<Connection | "new" | null>(null);
  const [projectEditor, setProjectEditor] = useState<Connection | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [now, setNow] = useState(Date.now);
  const [pending, setPending] = useState<VaultUseRequest | null>(null);
  const [metadataFresh, setMetadataFresh] = useState(false);
  const refreshRevision = useRef(0);
  const hasVault = items.some(item => item.credential_source === "vault");
  const refresh = async (signal?: AbortSignal) => {
    const revision = ++refreshRevision.current;
    try {
      const rows = await api<Connection[]>("/services/mcp", undefined, undefined, signal);
      if (signal?.aborted || revision !== refreshRevision.current) return;
      setItems(rows); setNow(Date.now()); setMetadataFresh(true);
      setProjectEditor(previous => previous && !rows.some(row => row.id === previous.id) ? null : previous);
      setPending(previous => previous && rows.some(row => row.id === (previous.action.kind === "mcp" ? previous.action.connection_id : "") && row.grant_expires && Date.parse(row.grant_expires) > Date.now()) ? null : previous);
      setLoaded(true);
    } catch(cause) { if (!signal?.aborted && revision === refreshRevision.current) setMetadataFresh(false); throw cause; }
  };
  useEffect(() => { void action(refresh); }, [refreshKey]);
  useEffect(() => {
    if (!hasVault && !pending) return;
    const controller = new AbortController(); let loading = false;
    const load = async () => {
      if (document.hidden || loading) return;
      loading = true;
      try { await refresh(controller.signal); } catch { /* Keep the last metadata; approval still requires a fresh server check. */ }
      finally { loading = false; }
    };
    const timer = setInterval(() => void load(), 5000);
    document.addEventListener("visibilitychange", load);
    return () => { controller.abort(); clearInterval(timer); document.removeEventListener("visibilitychange", load); };
  }, [hasVault, pending?.id]);
  useEffect(() => {
    if (!items.some(item => item.credential_source === "vault" && item.grant_expires)) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [items]);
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
      <button className="secondary" disabled={busy || editor !== null || projectEditor !== null} onClick={() => setEditor("new")}>
        <Plus size={16} /> {tr("Verbindung hinzufügen")}
      </button>
    </div>
    <p className="muted">{tr("Hinterlegte Zugänge sind dauerhaft freigegeben. Zugänge aus Lumen Vault benötigen eine Sitzungsfreigabe von höchstens einer Stunde. Beide erlauben alle Dienstwerkzeuge, einschließlich Änderungen auf deinen Auftrag hin. Projekte benötigen eine eigene Projektfreigabe. Code, Routinen und Lernsitzungen erhalten diesen Zugriff nicht automatisch.")}</p>
    {pending && <div className="vault-notice remote-mcp-pending" role="status">
      <p>{tr("Die Anfrage ist in Lumen Vault bereit. Entsperre deinen persönlichen Tresor und prüfe dort die Sitzungsfreigabe.")}</p>
      <a href="?app=vault">{tr("Lumen Vault öffnen")}</a>
    </div>}
    {loaded && !items.length && <p className="muted">{tr("Noch keine Remote-MCP-Verbindungen freigegeben.")}</p>}
    {items.map(item => {
      const vault = item.credential_source === "vault";
      const expires = item.grant_expires ? Date.parse(item.grant_expires) : NaN;
      const mayHaveGrant = vault && item.enabled && Number.isFinite(expires) && expires > now;
      const active = metadataFresh && mayHaveGrant;
      return <div key={item.id}><div className="list-row">
      <Cable size={18} aria-hidden="true" />
      <span><strong>{item.title}</strong><small>{item.origin}</small>
        {vault && <small>{tr("Zugang aus Lumen Vault")}{item.vault_entry_title && <> · {item.vault_entry_title}</>}</small>}
        <small>{vault ? tr(!metadataFresh ? "Status nicht verfügbar" : active ? "Für diese Sitzung freigegeben" : "Freigabe im Tresor erforderlich") : tr(item.enabled ? "Werkzeugzugriff aktiviert" : "Werkzeugzugriff deaktiviert")}
          {active && <> · {tr("Bis")} {new Date(expires).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</>}
          {!vault && item.has_headers && <> · {tr("Authentifizierungsheader hinterlegt")}</>}
          {item.target_approval_required && <> · {tr("Zielzulassung erforderlich")}</>}
        </small>
        {!!item.project_ids?.length && <small>{tr("Für eigene Gespräche in Projekten freigegeben")}: {item.project_ids.length}</small>}
      </span>
      <div className="remote-mcp-actions">{vault ? mayHaveGrant ? <button className="secondary" disabled={busy || editor !== null || projectEditor !== null} onClick={() => void run(() => api(`/services/mcp/${item.id}/grant`, undefined, "DELETE"))}>{tr("Freigabe beenden")}</button>
        : <button className="secondary" disabled={busy || editor !== null || projectEditor !== null} onClick={() => void run(async () => {
          const request = await api<VaultUseRequest>(`/services/mcp/${item.id}/renew`, {});
          if (request.action.kind !== "mcp" || request.action.connection_id !== item.id || request.scope !== "personal" || request.state !== "pending" || request.expired)
            throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
          setPending(request);
        })}>{tr("Erneut freigeben")}</button>
        : <button className="secondary" disabled={busy || editor !== null || projectEditor !== null} onClick={() => setEditor(item)}>{tr("Bearbeiten")}</button>}
      <button className="secondary" disabled={busy || editor !== null || projectEditor !== null} onClick={() => setProjectEditor(item)}>{tr("Projektfreigaben")}</button>
      <button className="danger" disabled={busy || editor !== null || projectEditor !== null} onClick={() => {
        if (window.confirm(tr("Diese Remote-MCP-Verbindung widerrufen? Laufende Aufträge verlieren den Zugriff.")))
          void run(() => api("/services/" + item.id, undefined, "DELETE"));
      }}>{tr("Widerrufen")}</button></div>
    </div>{projectEditor?.id === item.id && <MCPProjectGrants key={projectEditor.id}
      selected={projectEditor.project_ids ?? []} vault={projectEditor.credential_source === "vault"} busy={busy}
      onClose={() => setProjectEditor(null)} onSave={project_ids => run(async () => {
        await api(`/services/mcp/${projectEditor.id}/projects`, { revision: projectEditor.revision, project_ids, allow_tools: project_ids.length > 0 }, "PUT");
        setProjectEditor(null);
      })} />}</div>;})}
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
      <p className="muted">{tr("Endpunkt und Header bleiben vor dem KI-Modell verborgen. Hinterlegte Zugänge werden verschlüsselt gespeichert und können von der Serververwaltung entschlüsselt werden.")}</p>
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
