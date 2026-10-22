import { AppIcon } from "./app-icon";
import { useEffect, useRef, useState } from "react";
import { Bell, Check, Clock, ExternalLink, X, Undo2 } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { Empty, PageTitle } from "./ui";

type Notice = { id:number; task_id:string|null; title:string; body:string;
  created:string; read:boolean; archived:boolean; snoozed_until:string|null; state_revision:number; attention:boolean; proactive:boolean };
type Inbox = { items:Notice[]; next:number|null; unread:number };
type Preferences = { proactive_push:boolean; revision:number };

export function NotificationPreferences() {
  const [value,setValue]=useState<Preferences|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    api<Preferences>("/notifications/preferences",undefined,undefined,controller.signal).then(setValue).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return ()=>controller.abort();
  },[]);
  async function change(enabled:boolean) {
    if(!value)return;
    setBusy(true);setError("");
    try {setValue(await api<Preferences>("/notifications/preferences",{revision:value.revision,proactive_push:enabled},"PUT"));}
    catch(e) {setError((e as Error).message);try {setValue(await api<Preferences>("/notifications/preferences"));} catch {setValue(null);}}
    finally {setBusy(false);}
  }
  return <div className="form-panel">
    <h3>{tr("Proaktive Hinweise")}</h3>
    <p>{tr("Neue relevante Funde erscheinen in Lumen Notification. Unveränderte Funde bleiben still; die Ruhezeiten deiner Routine gelten weiter.")}</p>
    <label className="check"><input type="checkbox" checked={value?.proactive_push??false} disabled={!value||busy}
      onChange={e=>void change(e.target.checked)}/>{tr("Proaktive Hinweise zusätzlich aufs Handy senden")}</label>
    <p className="muted">{tr("Dafür müssen Push-Mitteilungen in Lumen Mobile aktiviert sein. Auf dem Sperrbildschirm erscheint nur ein allgemeiner Hinweis; die Inhalte bleiben in Lumen.")}</p>
    {busy && <p role="status">{tr("Wird gespeichert …")}</p>}
    {error && <p role="alert" className="error">{error}</p>}
  </div>;
}

export function NotificationBell({ open }: { open:()=>void }) {
  const [unread,setUnread]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    const poll=()=>{if(!document.hidden) api<Inbox>("/notifications",undefined,undefined,controller.signal).then(r=>setUnread(r.unread)).catch(()=>{});};
    poll();const timer=setInterval(poll,30000);
    return ()=>{controller.abort();clearInterval(timer);};
  },[]);
  return <button onClick={open} aria-label={"Lumen Notification"+(unread?` · ${unread}`:"")} title="Lumen Notification" className="notification-bell">
    <AppIcon name="notification"/>{unread>0 && <span className="notification-dot"/>}
  </button>;
}

export function Notifications({ openTask }: { openTask:(id:string)=>Promise<void> }) {
  const [items,setItems]=useState<Notice[]>([]),[next,setNext]=useState<number|null>(null),
    [error,setError]=useState(""),[busy,setBusy]=useState(false),[query,setQuery]=useState(""),[filter,setFilter]=useState("all");
  const generation=useRef(0);
  const mutating=useRef(false);
  async function load(after=0) {
    if(mutating.current)return;
    const run=++generation.current;
    setBusy(true);
    try {
      const result=await api<Inbox>("/notifications?after="+after);
      if(run!==generation.current)return;
      setItems(old=>after?[...old.filter(row=>!result.items.some(fresh=>fresh.id===row.id)),...result.items]:result.items);
      setNext(result.next);
    } catch(e) {if(run===generation.current)setError((e as Error).message);}
    finally {if(run===generation.current)setBusy(false);}
  }
  useEffect(()=>{load();const timer=setInterval(()=>{if(!document.hidden)load();},30000);return ()=>{generation.current++;clearInterval(timer);};},[]);
  async function change(row:Notice, values:Record<string,unknown>) {
    mutating.current=true;++generation.current;
    setBusy(true);setError("");
    try {
      const fresh=await api<Notice>("/notifications/"+row.id,{revision:row.state_revision,...values});
      setItems(old=>old.map(item=>item.id===row.id && item.state_revision<=fresh.state_revision?fresh:item));
    } catch(e) {setError((e as Error).message);mutating.current=false;await load();}
    finally {mutating.current=false;setBusy(false);}
  }
  const now=Date.now();
  const shown=items.filter(row=>{
    const later=!!row.snoozed_until && Date.parse(row.snoozed_until)>now;
    return (row.title+" "+row.body).toLocaleLowerCase().includes(query.toLocaleLowerCase()) &&
      (filter==="history"?row.archived:!row.archived && (filter==="later"?later:!later && (filter!=="attention" || row.attention) && (filter!=="proactive" || row.proactive)));
  }).sort((a,b)=>Date.parse(b.created)-Date.parse(a.created));
  return <section className="notification-center">
    <PageTitle title="Lumen Notification" eyebrow={tr("Meldungen, Ergebnisse und Erinnerungen")}/>
    <div className="notification-toolbar">
      <input aria-label={tr("Meldungen durchsuchen")} placeholder={tr("Meldungen durchsuchen")} value={query} onChange={e=>setQuery(e.target.value)}/>
      <button disabled={busy} onClick={()=>{setError("");load();}}>{tr("Aktualisieren")}</button>
    </div>
    <div className="notification-filters" aria-label={tr("Meldungsansicht")}>
      {[["all","Alle"],["proactive","Proaktiv"],["attention","Braucht dich"],["later","Später"],["history","Verlauf"]].map(([key,label])=>
        <button key={key} className={filter===key?"active":""} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{tr(label)}</button>)}
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {!shown.length && <Empty icon={Bell} title={busy?tr("Wird geladen …"):tr("Hier ist gerade alles ruhig.")} text={tr("Neue Meldungen erscheinen in deiner Zentrale.")}/>}
    <div className="notification-cards" aria-busy={busy}>
      {shown.map(row=><article key={row.id} className={"notification-card "+(!row.read?"unread":"")}>
        <div className="notification-meta"><span><Bell size={16}/> {row.proactive?tr("Lumen · Proaktiver Hinweis"):"Lumen Server"} {!row.read && <b>{tr("Ungelesen")}</b>}</span>
          <time dateTime={row.created}>{new Date(row.created).toLocaleString(locale())}</time>
          <button aria-label={tr(row.archived?"Wiederherstellen":"Meldung schließen")} disabled={busy} onClick={()=>change(row,{archived:!row.archived})}>{row.archived?<Undo2 size={18}/>:<X size={18}/>}</button></div>
        <h2>{row.title}</h2>{row.body && <p style={{whiteSpace:"pre-wrap"}}>{row.body}</p>}
        <div className="notification-actions">
          {row.task_id && <button disabled={busy} onClick={async()=>{
            setError("");setBusy(true);
            try {await openTask(row.task_id!);}catch(e){setError((e as Error).message);}finally{setBusy(false);}
          }}><ExternalLink size={16}/>{tr("Ergebnis öffnen")}</button>}
          <button disabled={busy} onClick={()=>change(row,{read:!row.read})}><Check size={16}/>{tr(row.read?"Als ungelesen":"Gelesen")}</button>
          {!row.archived && <button disabled={busy} onClick={()=>change(row,{snoozed_until:row.snoozed_until && Date.parse(row.snoozed_until)>now?null:new Date(Date.now()+3600000).toISOString()})}><Clock size={16}/>{tr(row.snoozed_until && Date.parse(row.snoozed_until)>now?"Jetzt":"In einer Stunde")}</button>}
        </div>
      </article>)}
    </div>
    {next!==null && <button disabled={busy} onClick={()=>load(next)}>{tr("Weitere laden")}</button>}
    <p className="muted">{tr("Systemmeldungen anderer Programme bleiben auf deinem Desktop.")}</p>
  </section>;
}
