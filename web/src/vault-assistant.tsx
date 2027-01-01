import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { VaultWorker } from "./vault-client";

type Entry={id:string;title:string;kind:string;origin:string};
type Catalogue={scope:string;version_id:string;entries:Entry[];stale:boolean};
type HttpStep={method:string;path:string;body:unknown;delay_before_ms?:number;encoding?:"json"|"form_urlencoded";capture_values?:Record<string,string>;capture_token?:string|null;expect?:{pointer:string;equals:unknown}|null};
export type VaultUseRequest={id:string;scope:string;version_id:string;entry_id:string;title:string;origin:string;
  action:({kind?:undefined}&HttpStep)|{kind:"http";requests:HttpStep[]}|{kind:"mcp";title:string;path:string;connection_id:string;revision:number};reason:string;state:string;expired:boolean;target_approval_required:boolean;can_approve_target:boolean;grant_expires?:string|null};

function requestStatus(row:VaultUseRequest,metadataFresh:boolean) {
  if(row.expired&&row.state==="pending")return tr("Abgelaufen");
  if(row.state==="completed"&&row.action.kind==="mcp") {
    if(!metadataFresh)return tr("Status nicht verfügbar");
    const expires=Date.parse(row.grant_expires||"");
    return Number.isFinite(expires)&&expires>Date.now()
      ? `${tr("Für diese Sitzung freigegeben")} · ${tr("Bis")} ${new Date(expires).toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit"})}`
      : tr("Freigabe beendet – Verbindung bleibt gespeichert");
  }
  return tr(({completed:"Ausgeführt",declined:"Abgelehnt",executing:"Wird ausgeführt",failed:"Fehlgeschlagen",uncertain:"Ausgang unklar – nicht automatisch wiederholen"}[row.state]||row.state));
}

export function VaultRequestStatus({row,metadataFresh}:{row:VaultUseRequest;metadataFresh:boolean}) {
  return <p role="status">{requestStatus(row,metadataFresh)}</p>;
}

export function mcpRequestProblem(row:VaultUseRequest):string|null {
  if(row.action.kind!=="mcp")return null;
  if(row.scope!=="personal")return tr("MCP-Freigaben sind derzeit nur aus deinem persönlichen Tresor möglich.");
  try {
    const url=new URL(row.origin),action=row.action;
    if(url.protocol!=="https:" || url.origin!==row.origin || /[\u0000-\u001f\u007f\\]/.test(row.origin))throw Error();
    if(typeof action.path!=="string" || (action.path && (!action.path.startsWith("/") || action.path.startsWith("//") || /[\u0000-\u001f\u007f\\#]/.test(action.path))))throw Error();
    if(typeof action.title!=="string" || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(action.connection_id) || !Number.isSafeInteger(action.revision) || action.revision<0)throw Error();
  } catch { return tr("MCP-Freigaben benötigen eine gültige HTTPS-Adresse. Es wurden keine Zugangsdaten übertragen."); }
  return null;
}

export async function readyUseRequest(id:string, signal:AbortSignal) {
  const row=await api<VaultUseRequest>(`/vault/assistant/requests/${id}`,undefined,undefined,signal);
  if(signal.aborted || row.id!==id || row.state!=="pending" || row.expired)
    throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
  const problem=mcpRequestProblem(row);
  if(problem)throw Error(problem);
  if(row.target_approval_required!==false)
    throw Error(tr("Dieses Dienstziel muss zuerst von der Serververwaltung zugelassen werden."));
  return row;
}

export function VaultRequestPlan({row}:{row:VaultUseRequest}) {
  const problem=mcpRequestProblem(row);
  if(row.action.kind==="mcp")return <>
    <h4>{row.action.title}</h4><p>{row.reason}</p>
    <dl className="vault-mcp-plan"><div><dt>{tr("Zugang aus Lumen Vault")}</dt><dd>{row.title}</dd></div>
      <div><dt>{tr("Dienstziel")}</dt><dd>{problem?tr("Nicht verfügbar"):<code>{row.origin}{row.action.path}</code>}</dd></div></dl>
    {problem&&<p className="vault-notice error" role="alert">{problem}</p>}
    <small>{tr("Benötigt einen Bearer-Token. Token-ID/Secret-Paare werden für MCP noch nicht unterstützt.")}</small>
    {!row.action.path&&<p className="muted">{tr("Die vollständige MCP-Adresse wird erst bei deiner Freigabe aus diesem Eintrag gelesen.")}</p>}
    <p>{tr("Du erlaubst Lumen alle MCP-Werkzeuge dieses Dienstes für deine persönlichen Aufträge, einschließlich Änderungen.")}</p>
    <ul><li>{tr("Die Freigabe gilt für diese Anmeldesitzung, höchstens eine Stunde. Sie bleibt beim Sperren des Tresors aktiv.")}</li>
      <li>{tr("Abmelden, Sitzungsablauf, ein Serverneustart, ein geänderter Tresor oder Eintrag und dein Widerruf beenden die Freigabe.")}</li></ul>
    <small>{tr("Der Token bleibt im Connector-Arbeitsspeicher. Das KI-Modell erhält ihn nicht. Dienstinhalte können als Ergebnis zurückkommen.")}</small>
  </>;
  return <>
    <h4>{row.title}</h4><p>{row.reason}</p>
    {row.action.kind==="http"&&<p>{tr("Ein Ablauf · eine Erlaubnis. Jeder Schritt wird höchstens einmal ausgeführt.")}</p>}
    <ol className="vault-request-steps">{(row.action.kind==="http"?row.action.requests:[row.action]).map((step,index)=><li key={index}>
      {!!(step as HttpStep).delay_before_ms&&<small>{tr("Vor diesem Schritt warten:")} {((step as HttpStep).delay_before_ms!/1000).toLocaleString(locale())} s</small>}
      <code>{step.method} {row.origin}{step.path}</code>
      {step.encoding==="form_urlencoded"&&<small>{tr("Formulardaten: application/x-www-form-urlencoded")}</small>}
      {step.body!=null&&(row.action.kind==="http"?<details><summary>{tr("Anfragedetails")}</summary><pre>{JSON.stringify(step.body,null,2)}</pre></details>:<pre>{JSON.stringify(step.body,null,2)}</pre>)}
      {Object.entries(step.capture_values||{}).map(([name,path])=><small key={name}>{tr("Antwortwert bleibt im Connector:")} <code>{name} ← {path}</code></small>)}
      {step.capture_token&&<small>{tr("Sitzungstoken bleibt im Connector.")} <code>{step.capture_token}</code></small>}
      {step.expect&&<small>{tr("Antwort prüfen:")} <code>{step.expect.pointer} = {JSON.stringify(step.expect.equals)}</code></small>}
    </li>)}</ol>
  </>;
}

export function VaultTargetApproval({row,refresh}:{row:VaultUseRequest;refresh:()=>Promise<void>}) {
  const [plaintext,setPlaintext]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const problem=mcpRequestProblem(row);
  if(problem)return null;
  if(row.target_approval_required===false) return null;
  const http=row.origin.startsWith("http:");
  return <section className="vault-target-approval vault-notice" aria-label={tr("Dienstziel zulassen")}>
    <h4>{tr("Zielzulassung erforderlich")}</h4>
    <p>{tr("Der Server darf dieses Dienstziel noch nicht erreichen. Es wurden keine Zugangsdaten übertragen und keine Schritte ausgeführt.")}</p>
    <code>{row.origin}</code>
    {row.can_approve_target ? <>
      <p>{tr("Du kannst als Serververwaltung dieses genaue Ziel dauerhaft zulassen. Den oben gezeigten Ablauf erlaubst du danach separat im Tresor.")}</p>
      {http&&<label className="vault-notice error"><input type="checkbox" checked={plaintext} disabled={busy} onChange={e=>setPlaintext(e.target.checked)}/>
        {tr("Dieses Ziel verwendet unverschlüsseltes HTTP. Zugangsdaten und Sitzung können im Netzwerk mitgelesen werden. Dieses genaue HTTP-Ziel trotzdem zulassen.")}</label>}
      <button type="button" className="primary" disabled={busy||(http&&!plaintext)} onClick={()=>{
        setBusy(true);setError("");
        void api("/services/origins",{purpose:"service",origin:row.origin,allow_plaintext:plaintext}).then(async()=>{if(mounted.current)await refresh();})
          .catch(e=>mounted.current&&setError(e.message)).finally(()=>mounted.current&&setBusy(false));
      }}>{tr(busy?"Ziel wird geprüft …":"Dieses Dienstziel zulassen")}</button>
    </>:<p>{tr("Öffne Lumen Server im Browser mit einem Administrationskonto und prüfe diese Anfrage. Eine gekoppelte App erhält dadurch keine Verwaltungsrechte.")}</p>}
    {error&&<p role="alert">{tr(error)}</p>}
  </section>;
}

export function VaultAssistant({scope,worker,version,revision,busy,signal,isCurrent,requestId}:{requestId?:string;scope:string;worker:VaultWorker|null;version:string|null;revision:number;busy:boolean;signal:AbortSignal;isCurrent:(w:VaultWorker,v:string)=>boolean}) {
  const publication=useRef<Promise<void>|null>(null);
  const refreshRevision=useRef(0);
  const [catalogue,setCatalogue]=useState<Catalogue|null>(null),[requests,setRequests]=useState<VaultUseRequest[]>([]),
    [error,setError]=useState(""),[working,setWorking]=useState(false);
  const [metadataFresh,setMetadataFresh]=useState(false);
  const [plaintext,setPlaintext]=useState<Record<string,boolean>>({});
  const refresh=async()=>{
    const revision=++refreshRevision.current;
    try {
      const [catalogues,rows]=await Promise.all([api<Catalogue[]>("/vault/assistant/catalogue"),api<VaultUseRequest[]>("/vault/assistant/requests")]);
      if(revision!==refreshRevision.current)return;
      setCatalogue(catalogues.find(c=>c.scope===scope)||null); setRequests(rows.filter(r=>r.scope===scope));setMetadataFresh(true);
    } catch(cause) { if(revision===refreshRevision.current)setMetadataFresh(false);throw cause; }
  };
  useEffect(()=>{let active=true;
    const load=()=>{if(active) void refresh().catch(e=>active&&setError(e.message));};
    load(); const timer=setInterval(load,5000);return()=>{active=false;clearInterval(timer);};
  },[scope]);
  const publish=():Promise<void>=>{
    if(publication.current) return publication.current;
    const pending=(async()=>{
    if(!worker || !version) throw Error(tr("Tresor zuerst entsperren und speichern."));
    const entries=await worker.call<Entry[]>("catalogue"),deleted=await worker.call<string[]>("deleted");
    if(signal.aborted || !isCurrent(worker,version)) return;
    await api("/vault/assistant/catalogue",{scope,version_id:version,entries,deleted},"PUT",signal);
    await refresh();
    })();
    publication.current=pending;
    void pending.finally(()=>{if(publication.current===pending)publication.current=null;}).catch(()=>{});
    return pending;
  };
  useEffect(()=>{
    if(!worker || !version || busy) return;
    let active=true;
    void (async()=>{
      await publication.current?.catch(()=>{});
      if(active) await publish();
    })().catch(e=>active&&setError(e.message));
    return()=>{active=false;};
  },[worker,version,revision,busy]);
  const run=async(fn:()=>Promise<void>)=>{
    if(working)return;setWorking(true);setError("");
    try{await fn();await refresh();}catch(e){setError(e instanceof Error?e.message:tr("Aktion fehlgeschlagen."));}
    finally{setWorking(false);}
  };
  const approve=async(row:VaultUseRequest)=>{
    if(!worker || version!==row.version_id || row.expired || !isCurrent(worker,row.version_id)) throw Error(tr("Tresor zuerst entsperren und abgleichen."));
    const fresh=await readyUseRequest(row.id,signal);
    if(fresh.scope!==scope || fresh.version_id!==row.version_id || fresh.entry_id!==row.entry_id || fresh.origin!==row.origin || JSON.stringify(fresh.action)!==JSON.stringify(row.action))
      throw Error(tr("Die Anfrage wurde inzwischen geändert. Bitte erneut prüfen."));
    if(signal.aborted || !isCurrent(worker,row.version_id)) throw Error(tr("Tresor gesperrt."));
    // Only this explicit button handler may ask the crypto worker for credential fields.
    const http=row.action.kind==="http",mcp=row.action.kind==="mcp";
    if(http&&row.origin.startsWith("http:")&&!plaintext[row.id])throw Error(tr("Bitte den unverschlüsselten Ablauf ausdrücklich erlauben."));
    const credentials=await worker.call<Record<string,string>>(mcp?"mcpCredentials":http?"httpCredentials":"actionCredentials",row.entry_id,row.origin,...(row.action.kind==="mcp"?[row.action.path]:[]));
    try {
      if(signal.aborted || !isCurrent(worker,row.version_id)) throw Error(tr("Tresor gesperrt."));
      // The exact waits shown above are acknowledged; the server refuses any other timing.
      const delays=row.action.kind==="http"?row.action.requests.map(step=>step.delay_before_ms||0):[];
      await api(mcp?`/services/mcp/requests/${row.id}/approve`:`/vault/assistant/requests/${row.id}/approve`,http?{...credentials,allow_plaintext:!!plaintext[row.id],...(delays.some(Boolean)?{confirmed_delays:delays}:{})}:credentials,"POST",signal);
    }
    finally{for(const key of Object.keys(credentials)) credentials[key]="";}
  };
  return <section className="vault-assistant" aria-label={tr("Lumen Zugriff")}>
    <h3>{tr("Lumen Zugriff")}</h3>
    {!requestId&&<details><summary>{tr("Welche Daten Lumen sehen darf")}</summary><p>{tr("Lumen darf Namen, Typen und Dienste erkennen – auch bei gesperrtem Tresor. Passwörter, Schlüssel, Codes und private Notizen bleiben geschützt.")}</p>
    {catalogue?<>
      <p role="status">{catalogue.entries.length} {tr("Einträge für Lumen sichtbar")}{catalogue.stale?" · "+tr("Verzeichnis veraltet. Bitte entsperren und abgleichen."):""}</p>
    </>:<p>{tr("Nach dem Entsperren werden die sichtbaren Einträge automatisch aktualisiert.")}</p>}
    <p>{tr("Einzelne Einträge kannst du unter Bearbeiten mit „Für Lumen nicht freigeben“ vollständig ausblenden.")}</p>
    <small>{tr("Das Verzeichnis enthält keine Secrets. Die sichtbaren Namen können an dein KI-Modell gelangen. Du prüfst und erlaubst den angefragten Zugriff im Tresor.")}</small></details>}
    {error&&<p className="vault-notice error" role="alert">{tr(error)}</p>}
    {requests.filter(row=>!requestId||row.id===requestId).map(row=><article key={row.id} className="vault-use-request">
      <VaultRequestPlan row={row}/>
      {row.state==="pending"&&!row.expired?<>
        {row.action.kind!=="mcp"&&<p>{tr("Einmalige Verwendung: Der Connector erhält den Zugang nur für diese Aktion. Das KI-Modell erhält kein Secret. Dienstinhalte können als Ergebnis zurückkommen.")}</p>}
        <VaultTargetApproval row={row} refresh={refresh}/>
        {!worker&&!row.target_approval_required&&<p>{tr("Zum Erlauben den Tresor oben entsperren.")}</p>}
        {row.action.kind==="http"&&row.origin.startsWith("http:")&&<label className="vault-notice error">
          <input type="checkbox" checked={!!plaintext[row.id]} disabled={working}
            onChange={e=>setPlaintext({...plaintext,[row.id]:e.target.checked})}/>
          {tr("HTTP ist unverschlüsselt. Zugangsdaten und Sitzung können im Netzwerk mitgelesen werden. Diesen Ablauf trotzdem erlauben.")}
        </label>}
        <div className="vault-request-actions"><button className="secondary" disabled={working} onClick={()=>void run(()=>api(`/vault/assistant/requests/${row.id}/decline`,{}))}>{tr("Ablehnen")}</button>
        <button className="primary" disabled={!metadataFresh||!!mcpRequestProblem(row)||row.target_approval_required!==false||working||busy||!worker||version!==row.version_id||!!catalogue?.stale||(row.action.kind==="http"&&row.origin.startsWith("http:")&&!plaintext[row.id])} onClick={()=>void run(()=>approve(row))}>{tr(row.action.kind==="mcp"?"Für diese Sitzung freigeben":row.action.kind==="http"?"Diesen Ablauf einmal erlauben":"Diese Aktion einmal erlauben")}</button></div>
      </>:<VaultRequestStatus row={row} metadataFresh={metadataFresh}/>}
    </article>)}
  </section>;
}
