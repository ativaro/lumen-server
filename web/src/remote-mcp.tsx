import { desktopRequirements } from "./desktop-requirements";
import { useEffect, useRef, useState } from "react";
import { Cable, Plus } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { VaultUseRequest } from "./vault-assistant";
import { MCPContextGrants, grantLabels, type MCPContext } from "./remote-mcp-contexts";
import "./remote-mcp.css";
import {MCPLogin} from './mcp-login';
import {ServiceList,ServiceSetup,useDirectory} from './service-setup';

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
  code_ids?: string[];
  routine_ids?: string[];
  oauth?: boolean;
  oauth_ready?: boolean;
  /** Set while the person's own client is saved: where the service sends the person back. */
  oauth_redirect?: string;
  /** With `oauth_redirect`: the rights to choose among at the sign-in, and those picked (`null`: all). */
  oauth_scopes?: string[];
  oauth_chosen?: string[] | null;
  /** A program on the person's computer instead of an endpoint. */
  program?: { device: string; id: string; name: string; device_name?: string | null };
  connected?: boolean;
  /** Its saved data cannot be used: the sentence that says so. It is connected again from scratch or removed. */
  broken?: string;
};
type Computer = { device: string; device_name: string; connected: boolean; programs: { id: string; name: string }[] };
/** What to show for a connection's origin: a program on a computer has no address. */
export const connectionPlace = (origin?: string) => origin?.startsWith("desktop://") ? tr("Programm auf deinem Rechner") : origin;
const grantFields = { projects: "project_ids", code: "code_ids", routines: "routine_ids" } as const;
type Action = (fn: () => Promise<unknown>) => Promise<void>;

export function RemoteMCP({ action, refreshKey = 0 }: { action: Action; refreshKey?: number }) {
  const [items, setItems] = useState<Connection[]>([]);
  const [editor, setEditor] = useState<Connection | "new" | null>(null);
  // Adding a connection starts at the known services: `""` shows the list, an entry's id its steps.
  const [guide, setGuide] = useState<string | null>(null);
  const { directory, error: directoryError, load: loadDirectory } = useDirectory(guide !== null);
  const [checks,setChecks] = useState<Record<string,string>>({});
  // Even a public directory can list tools. None is safe to invoke just to try an unknown service.
  async function inspect(id:string, listed=false) {
    const report=(message:string)=>setChecks(previous=>({...previous,[id]:message}));
    if(!listed){
      report(tr("Lumen sieht gerade nach …"));
      try{await api("/services/mcp/"+id+"/check",{});}
      catch(cause){report(tr("Werkzeugliste nicht erreichbar. Prüfe Adresse und Anmeldung.")+" "+(cause as Error).message);return;}
    }
    report(tr("Werkzeugliste erreichbar. Zugriff auf Daten ungeprüft, da Lumen kein Werkzeug aufgerufen hat."));
  }
  const [contextEditor, setContextEditor] = useState<{connection:Connection; kind:MCPContext} | null>(null);
  const grantTrigger = useRef<HTMLButtonElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [oauth,setOAuth] = useState(false);
  const [onComputer,setOnComputer] = useState(false);
  const [computers,setComputers] = useState<Computer[]|null>(null);
  useEffect(()=>{setOAuth(editor !== 'new' && !!editor?.oauth);setOnComputer(editor !== 'new' && !!(editor?.program||editor?.broken&&editor.origin.startsWith("desktop://")));},[editor]);
  // What the person's computers offer changes while the form is open.
  useEffect(()=>{
    if(!editor||!onComputer)return;
    const controller=new AbortController();
    const load=()=>void api<Computer[]>("/services/mcp/programs",undefined,undefined,controller.signal).then(setComputers,cause=>{if(!controller.signal.aborted)setError((cause as Error).message);});
    load();const timer=setInterval(load,5000);
    return()=>{controller.abort();clearInterval(timer);setComputers(null);};
  },[editor,onComputer]);
  useEffect(() => { if (!contextEditor && !busy) grantTrigger.current?.focus(); }, [contextEditor, busy]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [now, setNow] = useState(Date.now);
  const [pending, setPending] = useState<VaultUseRequest | null>(null);
  const [metadataFresh, setMetadataFresh] = useState(false);
  const refreshRevision = useRef(0);
  const hasVault = items.some(item => item.credential_source === "vault");
  const hasProgram = items.some(item => item.program);
  const focusedConnection=useRef<string|null>(null);
  useEffect(()=>{
    const id=new URLSearchParams(location.search).get('connection');
    if(!id||focusedConnection.current===id||!items.some(item=>item.id===id))return;
    const target=document.getElementById('mcp-'+id);if(target){focusedConnection.current=id;target.scrollIntoView({block:'center'});target.focus({preventScroll:true});}
  },[items]);

  const refresh = async (signal?: AbortSignal) => {
    const revision = ++refreshRevision.current;
    try {
      const rows = await api<Connection[]>("/services/mcp", undefined, undefined, signal);
      if (signal?.aborted || revision !== refreshRevision.current) return;
      setItems(rows); setNow(Date.now()); setMetadataFresh(true);
      setContextEditor(previous => previous && !rows.some(row => row.id === previous.connection.id) ? null : previous);
      setPending(previous => previous && rows.some(row => row.id === (previous.action.kind === "mcp" ? previous.action.connection_id : "") && row.grant_expires && Date.parse(row.grant_expires) > Date.now()) ? null : previous);
      setLoaded(true);
    } catch(cause) { if (!signal?.aborted && revision === refreshRevision.current) setMetadataFresh(false); throw cause; }
  };
  useEffect(() => { void action(refresh); }, [refreshKey]);
  useEffect(() => {
    if (!hasVault && !hasProgram && !pending) return;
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
  }, [hasVault, hasProgram, pending?.id]);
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
  // Nothing of a broken one is kept: the form asks for everything again.
  const kept = current?.broken ? null : current;
  const entry = directory?.entries.find(item => item.id === guide);
  const blocked = busy || editor !== null || guide !== null || contextEditor !== null;
  return <section className="remote-mcp" aria-labelledby="remote-mcp-heading">
    <div className="section-heading">
      <div>
        <h3 id="remote-mcp-heading"><Cable size={18} /> {tr("Remote-MCP-Verbindungen")}</h3>
        <p>{tr("Verbinde einen Dienst oder ein Programm auf deinem Rechner, dessen Werkzeuge Lumen für deine persönlichen Aufträge verwenden darf.")}</p>
      </div>
      <button className="secondary" disabled={blocked} onClick={() => { setGuide(""); }}>
        <Plus size={16} /> {tr("Verbindung hinzufügen")}
      </button>
    </div>
    <p className="muted">{tr("Hinterlegte Zugänge sind dauerhaft freigegeben. Zugänge aus Lumen Vault benötigen eine Sitzungsfreigabe von höchstens einer Stunde. Alle Werkzeuge eines Dienstes benutzt Lumen in deinen Aufträgen nur, wenn du es bei der Verbindung erlaubst, und dann auch für Änderungen auf deinen Auftrag hin. Ohne diese Erlaubnis benutzen nur deine Apps die Verbindung. Projekte, Code und Routinen benötigen jeweils eine eigene Freigabe. Lernsitzungen erhalten keinen Dienstzugriff.")}</p>
    {pending && <div className="vault-notice remote-mcp-pending" role="status">
      <p>{tr("Die Anfrage ist in Lumen Vault bereit. Entsperre deinen persönlichen Tresor und prüfe dort die Sitzungsfreigabe.")}</p>
      <a href="?app=vault">{tr("Lumen Vault öffnen")}</a>
    </div>}
    {loaded && !items.length && <p className="muted">{tr("Noch keine Remote-MCP-Verbindungen freigegeben.")}</p>}
    {!!items.length && items.every(item => item.broken) && <p role="status">{tr("Keiner deiner Zugänge lässt sich lesen. Wurde der Dienstschlüssel des Servers ersetzt, bringt die vollständige Serversicherung sie zurück. Entferne dann nichts.")}</p>}
    {items.map(item => {
      const vault = item.credential_source === "vault";
      const expires = item.grant_expires ? Date.parse(item.grant_expires) : NaN;
      const mayHaveGrant = vault && item.enabled && Number.isFinite(expires) && expires > now;
      const active = metadataFresh && mayHaveGrant;
      return <div key={item.id} id={"mcp-"+item.id} tabIndex={-1}><div className="list-row">
      <Cable size={18} aria-hidden="true" />
      <span><strong>{item.title}</strong><small>{item.program ? <>{tr("Programm auf deinem Rechner")} · {item.program.name} · {item.program.device_name ?? tr("Rechner nicht mehr verbunden")}</> : item.origin}</small>
        {vault && <small>{tr("Zugang aus Lumen Vault")}{item.vault_entry_title && <> · {item.vault_entry_title}</>}</small>}
        {item.broken ? <small className="remote-mcp-broken">{tr(item.broken)}</small> : <><small>{vault ? tr(!metadataFresh ? "Status nicht verfügbar" : active ? "Für diese Sitzung freigegeben" : "Freigabe im Tresor erforderlich") : tr(!item.enabled ? "Werkzeugzugriff deaktiviert" : item.allow_tools ? "Werkzeugzugriff aktiviert" : "Nur für deine Apps")}
          {active && <> · {tr("Bis")} {new Date(expires).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })}</>}
          {!vault && item.has_headers && <> · {tr("Authentifizierungsheader hinterlegt")}</>}
          {item.oauth&&<> · {tr(item.oauth_ready?'Beim Dienst angemeldet':'Anmeldung beim Dienst erforderlich')}</>}
          {item.target_approval_required && <> · {tr("Zielzulassung erforderlich")}</>}
          {item.program && <> · {tr(item.connected ? "Programm erreichbar" : "Programm gerade nicht erreichbar")}</>}
        </small></>}
        {(Object.keys(grantFields) as MCPContext[]).map(kind => !!item[grantFields[kind]]?.length && <small key={kind}>{tr(grantLabels[kind])}: {item[grantFields[kind]]!.length}</small>)}
      </span>
      <div className="remote-mcp-actions">{vault ? mayHaveGrant ? <button className="secondary" disabled={blocked} onClick={() => void run(() => api(`/services/mcp/${item.id}/grant`, undefined, "DELETE"))}>{tr("Freigabe beenden")}</button>
        : <button className="secondary" disabled={blocked} onClick={() => void run(async () => {
          const request = await api<VaultUseRequest>(`/services/mcp/${item.id}/renew`, {});
          if (request.action.kind !== "mcp" || request.action.connection_id !== item.id || request.scope !== "personal" || request.state !== "pending" || request.expired)
            throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
          setPending(request);
        })}>{tr("Erneut freigeben")}</button>
        : <button className="secondary" disabled={blocked} onClick={() => setEditor(item)}>{tr(item.broken ? "Neu verbinden" : "Bearbeiten")}</button>}
      {item.allow_tools && (Object.keys(grantFields) as MCPContext[]).map(kind => {
        const expanded = contextEditor?.connection.id === item.id && contextEditor.kind === kind;
        return <button key={kind} className="secondary" aria-expanded={expanded} disabled={busy || editor !== null || guide !== null || (contextEditor !== null && !expanded)}
          onClick={event => { grantTrigger.current=event.currentTarget; setContextEditor(expanded ? null : {connection:item,kind}); }}>{tr(grantLabels[kind])}</button>;
      })}
      <button className="danger" disabled={blocked} onClick={() => {
        if (window.confirm(tr(item.broken ? "Diese Verbindung entfernen?" : "Diese Remote-MCP-Verbindung widerrufen? Laufende Aufträge verlieren den Zugriff.")))
          void run(() => api("/services/" + item.id, undefined, "DELETE"));
      }}>{tr(item.broken ? "Entfernen" : "Widerrufen")}</button></div>
    </div>
    {!item.program&&!vault&&item.enabled&&(!item.oauth||item.oauth_ready)&&<div className="remote-mcp-login">
      <p className="muted" role="status">{checks[item.id]??tr("Zugriff auf Daten ungeprüft.")}</p>
      <button className="secondary" type="button" disabled={busy} onClick={()=>void inspect(item.id)}>{tr("Werkzeugliste prüfen")}</button>
    </div>}
    {item.oauth&&<MCPLogin identity={item.id} ready={!!item.oauth_ready} own={item.oauth_redirect} scopes={item.oauth_scopes} chosen={item.oauth_chosen} disabled={busy} refresh={async()=>{await refresh();void inspect(item.id);}}/>}{contextEditor?.connection.id === item.id && <MCPContextGrants key={contextEditor.connection.id+contextEditor.kind}
      kind={contextEditor.kind} selected={contextEditor.connection[grantFields[contextEditor.kind]] ?? []} vault={contextEditor.connection.credential_source === "vault"} busy={busy}
      onClose={() => setContextEditor(null)} onSave={ids => run(async () => {
        await api(`/services/mcp/${contextEditor.connection.id}/${contextEditor.kind}`, { revision: contextEditor.connection.revision,
          ...(contextEditor.kind === "projects" ? {project_ids:ids} : {ids}), allow_tools: ids.length > 0 }, "PUT");
        setContextEditor(null);
      })} />}</div>;})}
    {guide !== null && (entry ? <ServiceSetup key={entry.id} entry={entry} directory={directory!} reload={loadDirectory}
      onClose={() => { setGuide(null); void run(async () => {}); }}
      onReady={async connection => { await refresh(); setGuide(null); void inspect(connection.id,!!entry.key); }} />
    : <>
      {directory ? <ServiceList entries={directory.entries} onPick={item => { setGuide(item.id); void loadDirectory(); }} />
        : <p role={directoryError ? "alert" : "status"}>{directoryError || tr("Wird geladen …")}</p>}
      <div className="actions">
        <button className="secondary" type="button" onClick={() => { setGuide(null); setEditor("new"); }}>{tr("Andere Adresse eintragen")}</button>
        <button className="text-button" type="button" onClick={() => setGuide(null)}>{tr("Abbrechen")}</button>
      </div>
    </>)}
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
      const [device, program] = String(data.get("program") ?? "").split(" ");
      void run(async () => {
        const id=current?.id ?? crypto.randomUUID();
        await api("/services/mcp", {
          id, revision: current?.revision ?? 0,
          title: String(data.get("title") ?? ""),
          // Without a pick an edited program connection keeps its program.
          ...(onComputer ? (program ? { program: { device, id: program } } : {}) : {
            ...(url ? { url } : {}), ...(oauth ? {headers:{}} : headers !== undefined ? { headers } : {}), oauth,
            allow_plaintext: !oauth && data.has("allow_plaintext") }),
          enabled: data.has("enabled"), allow_tools: data.has("allow_tools"),
        });
        setEditor(null);
        if (!onComputer && !oauth && data.has("enabled")) void inspect(id);
      });
    }}>
      <h4>{tr(current ? "Remote-MCP-Verbindung bearbeiten" : "Remote-MCP-Verbindung hinzufügen")}</h4>
      <label>{tr("Name")}<input name="title" required maxLength={100} defaultValue={current?.title ?? ""} autoComplete="off" disabled={busy} /></label>
      <label>{tr("Verbunden wird")}<select value={onComputer ? "computer" : "address"} disabled={busy || !!current} onChange={event => { setOnComputer(event.target.value === "computer"); setError(""); }}>
        <option value="address">{tr("Dienst unter einer Adresse")}</option><option value="computer">{tr("Programm auf deinem Rechner")}</option></select></label>
      {onComputer ? <>
        <label>{tr("Programm")}<select name="program" required={!kept} disabled={busy} defaultValue="">
          <option value="">{current?.program ? current.program.name + " · " + (current.program.device_name ?? tr("Rechner nicht mehr verbunden")) : tr(computers ? "Bitte wählen" : "Wird geladen …")}</option>
          {computers?.flatMap(computer => computer.programs.map(row => <option key={computer.device + row.id} value={computer.device + " " + row.id}>{row.name} · {computer.device_name}{computer.connected ? "" : " · " + tr("nicht verbunden")}</option>))}
        </select></label>
        {computers && !computers.length && <p className="muted" role="status">{desktopRequirements()}{" "}{tr("Noch kein Programm. Trage es in Lumen Desktop unter Serververbindung → „Programme für Lumen…“ ein; es erscheint hier, solange der Rechner verbunden ist.")}</p>}
        <p className="muted">{tr("Das Programm läuft auf deinem Rechner mit deinen Rechten, ohne Abschottung. In einem Gespräch, dem du zuschaust, nutzt Lumen seine Werkzeuge ohne „Einmal erlauben“.")}</p>
      </> : <>
      <label>{tr("Geheimer Endpunkt")}<input name="endpoint" type="password" required={!kept} maxLength={4096} autoComplete="new-password" spellCheck={false} disabled={busy}
        placeholder={tr(kept ? "Leer lassen, um den hinterlegten Endpunkt zu behalten" : "Vollständige HTTPS-Adresse des Remote-MCP-Dienstes")} /></label>
      <label>{tr('Anmeldemethode')}<select value={oauth?'oauth':'headers'} disabled={busy} onChange={event=>setOAuth(event.target.value==='oauth')}><option value="headers">{tr('Gespeicherter Zugang / Header')}</option><option value="oauth">{tr('Beim Dienst anmelden (OAuth)')}</option></select></label>
      {!oauth&&<label>{tr("Geheime Authentifizierungsheader (JSON, optional)")}<input name="headers" type="password" maxLength={66000} autoComplete="new-password" spellCheck={false} disabled={busy}
        placeholder={tr(kept ? "Leer lassen, um hinterlegte Header zu behalten" : "Optionales JSON-Objekt mit Headernamen und Werten")} /></label>
      }
      {!oauth&&current?.has_headers && <label className="checkbox-label"><input name="clear_headers" type="checkbox" disabled={busy} />{tr("Hinterlegte Header entfernen")}</label>}
      <p className="muted">{tr("Das Dienstziel muss von der Serververwaltung zugelassen sein. Der Server selbst startet keine Programme.")}</p>
      <p className="muted">{tr("Endpunkt und Header bleiben vor dem KI-Modell verborgen. Hinterlegte Zugänge werden verschlüsselt gespeichert und können von der Serververwaltung entschlüsselt werden.")}</p>
      {!oauth&&<label className="checkbox-label"><input name="allow_plaintext" type="checkbox" defaultChecked={current?.allow_plaintext ?? false} disabled={busy} />{tr("HTTP ohne Transportverschlüsselung ausdrücklich erlauben; Endpunkt, Header und Dienstinhalte können mitgelesen werden.")}</label>}
      </>}
      <label className="checkbox-label"><input name="enabled" type="checkbox" defaultChecked={kept?.enabled ?? true} disabled={busy} />{tr("Werkzeugzugriff aktivieren")}</label>
      <label className="checkbox-label"><input name="allow_tools" type="checkbox" defaultChecked={current?.allow_tools ?? false} required={onComputer} disabled={busy} />{tr("Ich erlaube Lumen dauerhaft, alle Werkzeuge dieses Dienstes für meine persönlichen Aufträge zu verwenden, einschließlich Änderungen.")}</label>
      {error && <p role="alert">{error}</p>}
      <div className="actions">
        <button className="primary" disabled={busy}>{tr("Verbindung speichern")}</button>
        <button className="secondary" type="button" disabled={busy} onClick={() => { setEditor(null); setError(""); }}>{tr("Abbrechen")}</button>
      </div>
    </form>}
  </section>;
}
