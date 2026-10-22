import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { VaultWorker } from "./vault-client";

type Entry={id:string;title:string;kind:string;origin:string};
type Catalogue={scope:string;version_id:string;entries:Entry[];stale:boolean};
type HttpStep={method:string;path:string;body:unknown;delay_before_ms?:number;encoding?:"json"|"form_urlencoded";capture_values?:Record<string,string>;capture_token?:string|null;expect?:{pointer:string;equals:unknown}|null};
export type VaultUseRequest={id:string;scope:string;version_id:string;entry_id:string;title:string;origin:string;
  action:({kind?:undefined}&HttpStep)|{kind:"http";requests:HttpStep[]};reason:string;state:string;expired:boolean;target_approval_required:boolean;can_approve_target:boolean};

export async function readyUseRequest(id:string, signal:AbortSignal) {
  const row=await api<VaultUseRequest>(`/vault/assistant/requests/${id}`,undefined,undefined,signal);
  if(signal.aborted || row.id!==id || row.state!=="pending" || row.expired)
    throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
  if(row.target_approval_required!==false)
    throw Error(tr("Dieses Dienstziel muss zuerst von der Serververwaltung zugelassen werden."));
  return row;
}

export function VaultRequestPlan({row}:{row:VaultUseRequest}) {
  return <>
    <h4>{row.title}</h4><p>{row.reason}</p>
    {row.action.kind==="http"&&<p>{tr("Ein Ablauf · eine Freigabe. Jeder Schritt wird höchstens einmal ausgeführt.")}</p>}
    <ol className="vault-request-steps">{(row.action.kind==="http"?row.action.requests:[row.action]).map((step,index)=><li key={index}>
      {!!step.delay_before_ms&&<small>{tr("Vor diesem Schritt warten:")} {(step.delay_before_ms/1000).toLocaleString(locale())} s</small>}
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
  if(row.target_approval_required===false) return null;
  const http=row.origin.startsWith("http:");
  return <section className="vault-target-approval vault-notice" aria-label={tr("Dienstziel zulassen")}>
    <h4>{tr("Zielzulassung erforderlich")}</h4>
    <p>{tr("Der Server darf dieses Dienstziel noch nicht erreichen. Es wurden keine Zugangsdaten übertragen und keine Schritte ausgeführt.")}</p>
    <code>{row.origin}</code>
    {row.can_approve_target ? <>
      <p>{tr("Du kannst als Serververwaltung dieses genaue Ziel dauerhaft zulassen. Den oben gezeigten Ablauf bestätigst du danach separat im Tresor.")}</p>
      {http&&<label className="vault-notice error"><input type="checkbox" checked={plaintext} disabled={busy} onChange={e=>setPlaintext(e.target.checked)}/>
        {tr("Dieses Ziel verwendet unverschlüsseltes HTTP. Zugangsdaten und Sitzung können im Netzwerk mitgelesen werden. Dieses genaue HTTP-Ziel trotzdem zulassen.")}</label>}
      <button type="button" className="primary" disabled={busy||(http&&!plaintext)} onClick={()=>{
        setBusy(true);setError("");
        void api("/services/origins",{purpose:"service",origin:row.origin,allow_plaintext:plaintext}).then(async()=>{if(mounted.current)await refresh();})
          .catch(e=>mounted.current&&setError(e.message)).finally(()=>mounted.current&&setBusy(false));
      }}>{tr(busy?"Ziel wird geprüft …":"Dieses Dienstziel zulassen")}</button>
    </>:<p>{tr("Öffne Lumen Server im Browser mit einem Administrationskonto und prüfe diese Anfrage. Eine gekoppelte App erhält dadurch keine Verwaltungsrechte.")}</p>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}

export function VaultAssistant({scope,worker,version,revision,busy,signal,isCurrent,requestId}:{requestId?:string;scope:string;worker:VaultWorker|null;version:string|null;revision:number;busy:boolean;signal:AbortSignal;isCurrent:(w:VaultWorker,v:string)=>boolean}) {
  const publication=useRef<Promise<void>|null>(null);
  const refreshRevision=useRef(0);
  const [catalogue,setCatalogue]=useState<Catalogue|null>(null),[requests,setRequests]=useState<VaultUseRequest[]>([]),
    [error,setError]=useState(""),[working,setWorking]=useState(false);
  const [plaintext,setPlaintext]=useState<Record<string,boolean>>({});
  const refresh=async()=>{
    const revision=++refreshRevision.current;
    const [catalogues,rows]=await Promise.all([api<Catalogue[]>("/vault/assistant/catalogue"),api<VaultUseRequest[]>("/vault/assistant/requests")]);
    if(revision!==refreshRevision.current)return;
    setCatalogue(catalogues.find(c=>c.scope===scope)||null); setRequests(rows.filter(r=>r.scope===scope));
  };
  useEffect(()=>{let active=true;
    const load=()=>{if(active) void refresh().catch(e=>active&&setError(e.message));};
    load(); const timer=setInterval(load,5000);return()=>{active=false;clearInterval(timer);};
  },[scope]);
  const publish=():Promise<void>=>{
    if(publication.current) return publication.current;
    const pending=(async()=>{
    if(!worker || !version) throw Error(tr("Tresor zuerst entsperren und speichern."));
    const entries=await worker.call<Entry[]>("catalogue");
    if(signal.aborted || !isCurrent(worker,version)) return;
    await api("/vault/assistant/catalogue",{scope,version_id:version,entries},"PUT",signal);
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
    const http=row.action.kind==="http";
    if(http&&row.origin.startsWith("http:")&&!plaintext[row.id])throw Error(tr("Bitte das HTTP-Risiko ausdrücklich bestätigen."));
    const credentials=await worker.call<Record<string,string>>(http?"httpCredentials":"actionCredentials",row.entry_id,row.origin);
    try {
      if(signal.aborted || !isCurrent(worker,row.version_id)) throw Error(tr("Tresor gesperrt."));
      const delays=row.action.kind==="http"?row.action.requests.map(s=>s.delay_before_ms||0):[];
      await api(`/vault/assistant/requests/${row.id}/approve`,http?{...credentials,allow_plaintext:!!plaintext[row.id],...(delays.some(Boolean)?{confirmed_delays:delays}:{})}:credentials,"POST",signal);
    }
    finally{for(const key of Object.keys(credentials)) credentials[key]="";}
  };
  return <section className="vault-assistant" aria-label={tr("Lumen Zugriff")}>
    <h3>{tr("Lumen Zugriff")}</h3>
    {!requestId&&<><p>{tr("Lumen darf Namen, Typen und Dienste erkennen – auch bei gesperrtem Tresor. Passwörter, Schlüssel, Codes und private Notizen bleiben geschützt.")}</p>
    {catalogue?<>
      <p role="status">{catalogue.entries.length} {tr("Einträge für Lumen sichtbar")}{catalogue.stale?" · "+tr("Verzeichnis veraltet. Bitte entsperren und abgleichen."):""}</p>
    </>:<p>{tr("Nach dem Entsperren werden die sichtbaren Einträge automatisch aktualisiert.")}</p>}
    <p>{tr("Einzelne Einträge kannst du unter Bearbeiten mit „Für Lumen nicht freigeben“ vollständig ausblenden.")}</p>
    <small>{tr("Das Verzeichnis enthält keine Secrets. Die sichtbaren Namen können an dein KI-Modell gelangen. Jede Verwendung braucht eine gesonderte Bestätigung.")}</small></>}
    {error&&<p className="vault-notice error" role="alert">{error}</p>}
    {requests.filter(row=>!requestId||row.id===requestId).map(row=><article key={row.id} className="vault-use-request">
      <VaultRequestPlan row={row}/>
      {row.state==="pending"&&!row.expired?<>
        <p>{tr("Einmalige Verwendung: Der Connector erhält den Zugang nur für diese Aktion. Das KI-Modell erhält kein Secret. Dienstinhalte können als Ergebnis zurückkommen.")}</p>
        <VaultTargetApproval row={row} refresh={refresh}/>
        {!worker&&!row.target_approval_required&&<p>{tr("Für die Bestätigung den Tresor oben entsperren.")}</p>}
        {row.action.kind==="http"&&row.origin.startsWith("http:")&&<label className="vault-notice error">
          <input type="checkbox" checked={!!plaintext[row.id]} disabled={working}
            onChange={e=>setPlaintext({...plaintext,[row.id]:e.target.checked})}/>
          {tr("HTTP ist unverschlüsselt. Zugangsdaten und Sitzung können im Netzwerk mitgelesen werden. Diesen Ablauf trotzdem erlauben.")}
        </label>}
        <div className="vault-request-actions"><button className="secondary" disabled={working} onClick={()=>void run(()=>api(`/vault/assistant/requests/${row.id}/decline`,{}))}>{tr("Ablehnen")}</button>
        <button className="primary" disabled={row.target_approval_required!==false||working||busy||!worker||version!==row.version_id||!!catalogue?.stale||(row.action.kind==="http"&&row.origin.startsWith("http:")&&!plaintext[row.id])} onClick={()=>void run(()=>approve(row))}>{tr(row.action.kind==="http"?"Diesen Ablauf einmal erlauben":"Diese Aktion einmal erlauben")}</button></div>
      </>:<p role="status">{tr(row.expired&&row.state==="pending"?"Abgelaufen":({completed:"Ausgeführt",declined:"Abgelehnt",executing:"Wird ausgeführt",failed:"Fehlgeschlagen",uncertain:"Ausgang unklar – nicht automatisch wiederholen"}[row.state]||row.state))}</p>}
    </article>)}
  </section>;
}
