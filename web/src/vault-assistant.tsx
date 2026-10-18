import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import type { VaultWorker } from "./vault-client";

type Entry={id:string;title:string;kind:string;origin:string};
type Catalogue={scope:string;version_id:string;entries:Entry[];stale:boolean};
export type VaultUseRequest={id:string;scope:string;version_id:string;entry_id:string;title:string;origin:string;
  action:{method:string;path:string;body:unknown};reason:string;state:string;expired:boolean};

export function VaultAssistant({scope,worker,version,revision,busy,signal,isCurrent,requestId}:{requestId?:string;scope:string;worker:VaultWorker|null;version:string|null;revision:number;busy:boolean;signal:AbortSignal;isCurrent:(w:VaultWorker,v:string)=>boolean}) {
  const publication=useRef<Promise<void>|null>(null);
  const refreshRevision=useRef(0);
  const [catalogue,setCatalogue]=useState<Catalogue|null>(null),[requests,setRequests]=useState<VaultUseRequest[]>([]),
    [error,setError]=useState(""),[working,setWorking]=useState(false);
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
    // Only this explicit button handler may ask the crypto worker for credential fields.
    const credentials=await worker.call<Record<string,string>>("actionCredentials",row.entry_id,row.origin);
    try {
      if(signal.aborted || !isCurrent(worker,row.version_id)) throw Error(tr("Tresor gesperrt."));
      await api(`/vault/assistant/requests/${row.id}/approve`,credentials,"POST",signal);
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
      <h4>{row.title}</h4><p>{row.reason}</p>
      <code>{row.action.method} {row.origin}{row.action.path}</code>
      {row.action.body!==null&&<pre>{JSON.stringify(row.action.body,null,2)}</pre>}
      {row.state==="pending"&&!row.expired?<>
        <p>{tr("Einmalige Verwendung: Der Connector setzt den Zugang nur für diese Aktion ein. Dienstinhalte können an dein KI-Modell gelangen. Gib nur vertrauenswürdige Dienste frei: Manipulierte Antworten können Zugangsdaten enthalten.")}</p>
        {!worker&&<p>{tr("Für die Bestätigung den Tresor oben entsperren.")}</p>}
        <button disabled={working} onClick={()=>void run(()=>api(`/vault/assistant/requests/${row.id}/decline`,{}))}>{tr("Ablehnen")}</button>
        <button disabled={working||busy||!worker||version!==row.version_id||!!catalogue?.stale} onClick={()=>void run(()=>approve(row))}>{tr("Diese Aktion einmal erlauben")}</button>
      </>:<p role="status">{tr(row.expired&&row.state==="pending"?"Abgelaufen":({completed:"Ausgeführt",declined:"Abgelehnt",executing:"Wird ausgeführt",failed:"Fehlgeschlagen",uncertain:"Ausgang unklar – nicht automatisch wiederholen"}[row.state]||row.state))}</p>}
    </article>)}
  </section>;
}
