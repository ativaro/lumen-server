import {liveRefresh, invalidateLive} from "./live-refresh";
import { NotificationDelivery } from "./notification-delivery";
import { NotificationDecision } from "./notification-decision";
import { AppIcon } from "./app-icon";
import { useEffect, useRef, useState } from "react";
import { Bell, Check, Clock, ExternalLink, X, Undo2, MessageCircle, ShieldCheck, Lightbulb, TriangleAlert, CircleCheck, AlarmClock } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { Empty, PageTitle } from "./ui";
import { Answer } from "./answer";

export type Notice = { id:number; task_id:string|null; title:string; body:string;
  created:string; updated?:string; kind?:string; origin?:NoticeOrigin;observation_id?:string;source_current?:boolean; prepared?:{id:string;kind:'note'|'inbox_draft';title:string}[]; evidence?:{id:string;kind:string;revision:number;quote:string}[]; resolved?:boolean; read:boolean; archived:boolean; snoozed_until:string|null; state_revision:number; attention:boolean; proactive:boolean };
export type NoticeOrigin = { kind: 'task'|'service_call'|'project'|'code_run'|'file'|'note'|'inbox_message'|'inbox_draft'|'calendar_event'|'inbox_task'|'infrastructure'|'routine'|'day_watch'|'mail_draft'|'calendar_proposal'|'initiative_proposal'|'act'; id:string; item_id?:string;occurrence?:string;due?:string;starts_at?:string;event_revision?:number;initiative?:string;
  // A Mitteilung of a Bestand someone shares with the person: whose it is.
  owner?:string };
export type NoticeDraft = { prompt:string; parent_id:string|null; origin:NoticeOrigin|Record<string,never> };
type Inbox = { items:Notice[]; next:number|null; unread:number };
type Monitoring = {active:number;problems:number;checked:string|null};
export function NotificationPreferences() {
  return <div className="form-panel"><h3>{tr('Lumen Notification')}</h3><NotificationDelivery/></div>;
}

export function NotificationBell({ open }: { open:()=>void }) {
  const [unread,setUnread]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    let deadline: ReturnType<typeof setTimeout> | undefined;
    let previous: number | null = null;
    const poll=async()=>{if(document.hidden||controller.signal.aborted)return;
      try {
        const value=await api<{unread:number;next_change:string|null}>("/notifications/count",undefined,undefined,controller.signal);
        if(controller.signal.aborted)return;
        setUnread(value.unread);clearTimeout(deadline);
        if(previous!==null&&previous!==value.unread)invalidateLive("notification.clock");
        previous=value.unread;
        const at=value.next_change?Date.parse(value.next_change):NaN;
        if(Number.isFinite(at))deadline=setTimeout(()=>{invalidateLive("notification.clock");void poll();},Math.max(1000,Math.min(86400000,at-Date.now())));
      }catch{if(!controller.signal.aborted)deadline=setTimeout(()=>void poll(),5000);}
    };
    // Shared-calendar rights can change without an account event; recheck only the lean counter.
    void poll();const stop=liveRefresh(()=>void poll(),30000,kind=>kind!=="notification.clock"&&(/^(notification|calendar|inbox)\./.test(kind)||kind==="reset"),true);
    document.addEventListener('visibilitychange',poll);
    return ()=>{controller.abort();stop();clearTimeout(deadline);document.removeEventListener('visibilitychange',poll);};
  },[]);
  return <button onClick={open} aria-label={"Lumen Notification"+(unread?` · ${unread}`:"")} title="Lumen Notification" className="notification-bell">
    <AppIcon name="notification"/>{unread>0 && <span className="notification-dot"/>}
  </button>;
}

const intents: Record<string, {label:string; icon:typeof Bell; action:string}> = {
  message:{label:'Mitteilung',icon:Bell,action:'Öffnen'}, result:{label:'Ergebnis',icon:CircleCheck,action:'Ergebnis ansehen'},
  question:{label:'Rückfrage',icon:MessageCircle,action:'Antworten'}, decision:{label:'Entscheidung',icon:ShieldCheck,action:'Anfrage prüfen'},
  suggestion:{label:'Vorschlag',icon:Lightbulb,action:'Vorschlag ansehen'}, problem:{label:'Problem',icon:TriangleAlert,action:'Ursache prüfen'},
  reminder:{label:'Erinnerung',icon:AlarmClock,action:'Öffnen'},
};
export type NotificationActions = {
  canReply:()=>boolean; replied:(id:string)=>Promise<void>;
  openTask:(id:string)=>Promise<void>; discuss:(draft:NoticeDraft)=>Promise<boolean>; openOrigin:(origin:NoticeOrigin,noticeId:number)=>Promise<void>;
  openObservation?:(id:string)=>void;
};
export function Notifications({ openTask, discuss, openOrigin, openObservation, canReply, replied, today=false, showAll }: NotificationActions & {today?:boolean;showAll?:()=>void}) {
  const [items,setItems]=useState<Notice[]>([]),[next,setNext]=useState<string|null>(null),
    [error,setError]=useState(''),[busy,setBusy]=useState(true),[loaded,setLoaded]=useState(false),[query,setQuery]=useState(''),[filter,setFilter]=useState(today?'proactive':'open');
  const generation=useRef(0),mutating=useRef(false),replyIntent=useRef({signature:'',key:''});
  const [answer,setAnswer]=useState<{id:number;text:string;revision:number}|null>(null),[decision,setDecision]=useState<Notice|null>(null);
  const [monitoring,setMonitoring]=useState<Monitoring|null>(null);
  function changed(fresh:Notice){setItems(old=>[fresh,...old.filter(item=>item.id!==fresh.id)]);}
  useEffect(()=>{if(today)return;const params=new URLSearchParams(location.search),id=params.get('notice');if(!id||!/^\d{1,18}$/.test(id))return;let active=true;void api<Notice>('/notifications/'+id).then(row=>{if(!active)return;changed(row);setFilter(row.resolved?'done':'open');if(params.get('action')==='discuss')void talk(row);else if(params.get('action')==='review'){if(row.origin?.kind==='service_call')setDecision(row);else if(row.kind==='question')setAnswer({id:row.id,text:'',revision:row.state_revision});else void open(row);}}).catch(e=>{if(active)setError((e as Error).message);});return()=>{active=false;};},[]);
  async function load(after='') {
    if(mutating.current)return;
    const run=++generation.current;setBusy(true);
    try {
      const result=await api<{items:Notice[];next:string|null;monitoring?:Monitoring}>('/notifications/feed?'+new URLSearchParams({view:filter,q:query,cursor:after,limit:today?'5':'100'}));
      if(run!==generation.current)return;
      setItems(old=>after?[...old.filter(row=>!result.items.some(fresh=>fresh.id===row.id)),...result.items]:result.items);
      setNext(result.next);setError('');setLoaded(true);
      if(today)setMonitoring(result.monitoring??null);
    } catch(e) {if(run===generation.current)setError((e as Error).message);}
    finally {if(run===generation.current)setBusy(false);}
  }
  useEffect(()=>{if(answer||decision)return;const delay=setTimeout(()=>void load(),query?150:0),stop=liveRefresh(()=>{if(!document.hidden&&!answer&&!decision)void load();},30000,kind=>/^(notification|task|inbox|calendar)\./.test(kind)||kind==='reset');return ()=>{generation.current++;clearTimeout(delay);stop();};},[filter,query,!!answer,!!decision]);
  async function run(fn:()=>Promise<void>) {
    if(mutating.current)return;
    mutating.current=true;++generation.current;setBusy(true);setError('');
    try {await fn();} catch(e) {setError((e as Error).message);}
    finally {mutating.current=false;setBusy(false);}
  }
  async function change(row:Notice, values:Record<string,unknown>) {
    await run(async()=>{
      try {
        const fresh=await api<Notice>('/notifications/'+row.id,{revision:row.state_revision,...values});
        setItems(old=>old.map(item=>item.id===row.id&&item.state_revision<=fresh.state_revision?fresh:item));
      } catch(e) {mutating.current=false;await load();throw e;}
    });
  }
  async function talk(row:Notice) {
    await run(async()=>{await discuss(await api<NoticeDraft>('/notifications/'+row.id+'/context'));});
  }
  async function open(row:Notice) {
    if(row.observation_id&&openObservation){openObservation(row.observation_id);return;}
    if(row.origin?.kind==='service_call'){setDecision(row);return;}
    await run(async()=>{
      if(row.origin?.kind)await openOrigin(row.origin,row.id);
      else if(row.task_id)await openTask(row.task_id);
    });
  }
  async function reply(row:Notice) {
    if(!answer?.text.trim()||!canReply())return;
    const text=answer.text.trim(),signature=JSON.stringify([row.id,answer.revision,text]);
    if(replyIntent.current.signature!==signature)replyIntent.current={signature,key:crypto.randomUUID()};
    await run(async()=>{
      try{const result=await api<{task:{id:string};notification:Notice}>('/notifications/'+row.id+'/reply',{revision:answer.revision,text,request_id:replyIntent.current.key});
        changed(result.notification);setAnswer(null);await replied(result.task.id);
      }catch(e){mutating.current=false;await load();throw e;}
    });
  }
  const now=Date.now();
  const shown=items.filter(row=>{
    const later=!!row.snoozed_until&&Date.parse(row.snoozed_until)>now;
    // Under Heute the Wachdienst's notices, Vorhaben and Lumen's steps stand in their own list above (day-watch.tsx).
    if(today&&(row.origin?.kind==='day_watch'||row.origin?.kind==='act'||!!row.origin?.initiative))return false;
    return (filter==='history'?row.archived:!row.archived&&(filter==='done'?row.resolved:!row.resolved&&
       (filter==='later'?later:!later&&(filter!=='attention'||row.attention||['question','decision','problem'].includes(row.kind??''))&&(filter!=='proactive'||row.proactive))));
  }).sort((a,b)=>Date.parse(b.updated??b.created)-Date.parse(a.updated??a.created));
  return <section className={'notification-center'+(today?' today-results':'')}>
    {today?<div className="section-title"><h2>{tr('Für dich vorbereitet')}</h2><button className="text-button" onClick={showAll}>{tr('Alle Mitteilungen')}<ExternalLink size={15}/></button></div>:<>
    <PageTitle title="Lumen Notification" eyebrow={tr('DEIN DIREKTER DRAHT ZU LUMEN')}/>
    <p className="notification-intro">{tr('Ergebnisse, Rückfragen und nächste Schritte. Alles bleibt mit seinem Zusammenhang verbunden.')}</p>
    <div className="notification-toolbar">
      <input aria-label={tr('Meldungen durchsuchen')} placeholder={tr('Meldungen durchsuchen …')} value={query} onChange={e=>setQuery(e.target.value)}/>
      <button className="secondary" disabled={busy} onClick={()=>void load()}>{tr('Aktualisieren')}</button>
    </div>
    <div className="notification-filters" role="group" aria-label={tr('Meldungsansicht')}>
      {[["open","Offen"],["attention","Braucht dich"],["proactive","Proaktiv"],["later","Später"],["done","Erledigt"],["history","Verlauf"]].map(([key,label])=>
        <button key={key} className={filter===key?'active':''} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{tr(label)}</button>)}
    </div></>}
    {error&&<p className="error" role="alert">{error}<button onClick={()=>void load()} disabled={busy}>{tr('Erneut versuchen')}</button></p>}
    {today&&monitoring&&<p className={monitoring.problems?'error':'muted'} role={monitoring.problems?'alert':'status'}>{monitoring.problems?tr('Mindestens eine Beobachtung kann ihre Quellen gerade nicht prüfen. Bitte unter Mitdenken ansehen.'):monitoring.active?`${monitoring.active} ${tr('aktive Themen')}${monitoring.checked?' · '+tr('Zuletzt geprüft')+': '+new Date(monitoring.checked).toLocaleString(locale()):' · '+tr('Erste Prüfung steht aus')}`:tr('Noch kein Thema aktiv. Unter Mitdenken kannst du eines einrichten.')}</p>}
    {!error&&!shown.length&&<Empty icon={Bell} title={!loaded?tr('Ergebnisse werden geladen …'):tr(filter==='done'?'Noch keine erledigten Meldungen.':'Hier ist gerade alles ruhig.')} text={loaded?tr('Lumen meldet sich hier, wenn es etwas für dich gibt.'):tr('Die letzte Prüfung wird abgerufen.')}/>}
    <div className="notification-cards" aria-busy={busy}>
      {shown.map(row=>{
        const intent=intents[row.kind??'']??intents.message,Icon=intent.icon;
        return <article key={row.id} className={'notification-card '+(!row.read?'unread':'')}>
          <div className="notification-meta"><span className="notification-intent"><Icon size={18}/>{tr(intent.label)}
            {row.proactive&&<span>· {tr('Proaktiv')}</span>}{row.resolved&&<span>· {tr('Erledigt')}</span>}{!row.read&&<b>{tr('Neu')}</b>}</span>
            <time dateTime={row.updated??row.created}>{new Date(row.updated??row.created).toLocaleString(locale())}</time>
            <button aria-label={tr(row.archived?'Wiederherstellen':'Meldung schließen')} disabled={busy} onClick={()=>void change(row,{archived:!row.archived})}>{row.archived?<Undo2 size={18}/>:<X size={18}/>}</button>
          </div>
          <h2>{row.title}</h2>{row.body&&<Answer text={row.body}/>}{row.source_current===false&&<p className="muted">{tr("Die ursprünglichen Inhalte werden nicht mehr angezeigt.")}</p>}
          {!!row.prepared?.length&&<div className="notification-prepared">{row.prepared.map(item=><button key={item.kind+item.id} className="primary" disabled={busy} onClick={()=>void run(()=>openOrigin({kind:item.kind,id:item.id},row.id))}><ExternalLink size={16}/>{tr(item.kind==='note'?'Vorbereitete Notiz':'Antwortentwurf')} · {item.title}</button>)}</div>}
          {!!row.evidence?.length&&<details className="notification-evidence"><summary>{tr('Verwendete Quellen')} · {row.evidence.length}</summary>{row.evidence.map((source,index)=><div key={source.id+':'+index}><blockquote>{source.quote}</blockquote><button className="text-button" disabled={busy} onClick={()=>void run(()=>openOrigin(source.kind==='note'||source.kind==='file'||source.kind==='inbox_task'?{kind:source.kind,id:source.id}:row.origin!,row.id))}>{tr(source.kind==='note'?'Notiz öffnen':source.kind==='file'?'Datei öffnen':source.kind==='inbox_task'?'Aufgabe öffnen':'Projektquelle öffnen')} · {tr('Version')} {source.revision}<ExternalLink size={14}/></button></div>)}</details>}
          <div className="notification-actions">
            {row.kind==='question'?<button className="primary" disabled={busy} onClick={()=>setAnswer(answer?.id===row.id?answer:{id:row.id,text:'',revision:row.state_revision})}><MessageCircle size={17}/>{tr('Antworten')}</button>:
             (row.task_id||row.origin?.kind)&&<button className="primary" disabled={busy} onClick={()=>void open(row)}><ExternalLink size={17}/>{tr(intent.action)}</button>}
            {row.kind!=='question'&&<button className="secondary" disabled={busy||row.source_current===false} onClick={()=>void talk(row)}><MessageCircle size={17}/>{tr('Mit Lumen besprechen')}</button>}
            {!row.archived&&row.kind!=='decision'&&<button className="secondary" disabled={busy||row.source_current===false} onClick={()=>void change(row,{resolved:!row.resolved})}><CircleCheck size={17}/>{tr(row.resolved?'Wieder öffnen':'Erledigen')}</button>}
          </div>
          {answer?.id===row.id&&<form className="notification-reply" onSubmit={e=>{e.preventDefault();void reply(row);}}>
            <label htmlFor={'notice-answer-'+row.id}>{tr('Deine Antwort')}</label>
            <textarea id={'notice-answer-'+row.id} rows={3} maxLength={16000} autoFocus value={answer.text} disabled={busy} onChange={e=>setAnswer({...answer,text:e.target.value})}/>
            <p className="muted">{tr('Deine Antwort setzt das zugehörige Gespräch fort. Lumen erhält nur diese ausgewählte Mitteilung.')}</p>
            <div className="notification-actions"><button className="primary" disabled={busy||!answer.text.trim()}>{tr('Antwort senden')}</button><button type="button" disabled={busy} onClick={()=>setAnswer(null)}>{tr('Abbrechen')}</button></div>
          </form>}
          <div className="notification-state-actions">
            <button disabled={busy} onClick={()=>void change(row,{read:!row.read})}><Check size={15}/>{tr(row.read?'Als ungelesen':'Gelesen')}</button>
            {!row.archived&&!row.resolved&&<button disabled={busy} onClick={()=>void change(row,{snoozed_until:row.snoozed_until&&Date.parse(row.snoozed_until)>now?null:new Date(Date.now()+3600000).toISOString()})}><Clock size={15}/>{tr(row.snoozed_until&&Date.parse(row.snoozed_until)>now?'Jetzt anzeigen':'In einer Stunde')}</button>}
          </div>
        </article>;
      })}
    </div>
    {next!==null&&(today?<button onClick={showAll}>{tr('Alle Mitteilungen ansehen')}</button>:<button disabled={busy} onClick={()=>void load(next)}>{tr('Weitere laden')}</button>)}
    {decision&&<NotificationDecision notice={decision} close={()=>setDecision(null)} changed={changed}/>}
    {!today&&<p className="notification-footnote">{tr('Gelesen bedeutet gesehen. Erledigt heißt: Für dich ist nichts mehr offen. Freigaben werden gesondert bestätigt.')}</p>}
  </section>;
}
