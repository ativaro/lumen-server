import { useEffect, useRef, useState, type MutableRefObject } from "react";
import { Mail, Plus, Trash2 } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { usePurge } from "./purge";
import type { InboxAccount } from "./inbox-accounts";
import { MailComposer, draftLabel, type MailDraft, type ComposeIntent, type MailComposerHandle } from "./inbox-composer";
type DraftSummary=Omit<MailDraft,"body"|"body_html">;
export function InboxDrafts({userId,accounts,account,view,intent,canCreate,onDirty,onDetail,closeIntent,onCompose,onSaved,controller}:{
  userId?:string;accounts:InboxAccount[];account:string;view:string;intent:ComposeIntent|null;canCreate:boolean;onDirty:(value:boolean)=>void;
  onDetail:(value:boolean)=>void;closeIntent:()=>void;onCompose:(intent:Partial<ComposeIntent>)=>void;
  onSaved:(draft:MailDraft)=>void;controller:MutableRefObject<MailComposerHandle|null>;
}){
  const [rows,setRows]=useState<DraftSummary[]>([]),[more,setMore]=useState(false),[trash,setTrash]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const generation=useRef(0),pending=useRef(false);
  useEffect(()=>{onDetail(!!intent);return()=>onDetail(false);},[!!intent,onDetail]);
  async function load(older=false){const token=++generation.current,cursor=older?rows.at(-1)?.id:undefined;
    const data=await api<DraftSummary[]>("/inbox/drafts"+(cursor?"?before="+cursor:""));if(token!==generation.current)return;
    setRows(old=>older?[...old,...data.filter(row=>!old.some(item=>item.id===row.id))]:data);setMore(data.length===100);
  }
  async function act(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError("");try{await fn();}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
  useEffect(()=>{if(!intent)void act(()=>load());return()=>{generation.current++;};},[intent?.token]);
  const purge=usePurge("drafts",()=>void load().catch(e=>setError(e.message)));
  const pendingSend=rows.some(d=>["queued","sending"].includes(d.state||"")||d.state==="scheduled"&&!!d.detail);
  useEffect(()=>{if(!pendingSend||intent)return;const timer=setInterval(()=>{if(!pending.current&&!document.hidden)void load().catch(e=>setError(e.message));},2000);return()=>clearInterval(timer);},[pendingSend,!!intent]);
  // With an account chosen only its drafts go, by id, so the older pages are read first.
  async function emptyBin(){
    if(!account)return purge.ask({all:true});
    const all=[...rows];
    for(let older=more;older&&all.length;){const next=await api<DraftSummary[]>("/inbox/drafts?before="+all.at(-1)!.id);all.push(...next);older=next.length===100;}
    await purge.ask({ids:all.filter(d=>d.account_id===account&&d.state==="declined").map(d=>d.id)});
  }
  if(intent)return <MailComposer userId={userId} key={intent.token} initial={intent} accounts={accounts} canCreate={canCreate} onDirty={onDirty} onSaved={onSaved} onClose={closeIntent} controller={controller}/>;
  const visible=rows.filter(d=>(!account||d.account_id===account)&&(view==="scheduled"?d.state==="scheduled":view==="sent"?["accepted","uncertain","sending","queued"].includes(d.state||""):d.state===(trash?"declined":"pending")));
  return <section className="li-drafts" aria-label={tr("Entwürfe und Versand")}>
    <div className="li-pagehead"><h2>{tr(view==="scheduled"?"Geplant":view==="sent"?"Versandverlauf":trash?"Papierkorb":"Entwürfe")}</h2><div className="inline-actions">{view==="drafts"&&<button aria-pressed={trash} disabled={busy} onClick={()=>setTrash(v=>!v)}>{tr(trash?"Entwürfe":"Papierkorb")}</button>}{view==="drafts"&&trash&&visible.length>0&&<button disabled={!canCreate||busy} onClick={()=>void act(emptyBin)}><Trash2 size={16}/>{tr("Papierkorb leeren")}</button>}<button disabled={busy} onClick={()=>void act(()=>load())}>{tr("Aktualisieren")}</button></div></div>
    {error&&<p className="error" role="alert">{error}</p>}{busy&&<p role="status">{tr("Nachricht wird geladen …")}</p>}
    {visible.map(d=><div className="li-draft-entry" key={d.id}><button className="li-draft-row" disabled={busy} onClick={()=>void act(async()=>onCompose(await api<MailDraft>("/inbox/drafts/"+d.id)))}><Mail size={18}/><span><strong>{d.subject||tr("Ohne Betreff")}</strong><small>{d.recipients.join(", ")||tr("Empfänger noch offen")}</small></span><span>{tr(draftLabel(d.state||"",d.detail))}</span></button>{d.state==="declined"&&<button disabled={!canCreate||busy} onClick={()=>void act(()=>purge.ask({ids:[d.id]}))}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>}</div>)}
    {more&&<button disabled={busy} onClick={()=>void act(()=>load(true))}>{tr("Mehr laden")}</button>}
    {!visible.length&&<p className="li-empty">{tr(view==="scheduled"?"Keine geplanten Nachrichten.":view==="sent"?"Noch kein Versand aus Lumen.":trash?"Keine Entwürfe im Papierkorb.":"Keine Entwürfe. Beginne eine neue Nachricht.")}</p>}
    {purge.dialog}
    {canCreate&&account&&<button onClick={()=>onCompose({})}><Plus size={16}/>{tr("Neue Nachricht")}</button>}
  </section>;
}
