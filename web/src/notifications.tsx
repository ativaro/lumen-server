import {liveRefresh, invalidateLive} from "./live-refresh";
import { refreshQueue } from "./refresh-queue";
import { NotificationDelivery } from "./notification-delivery";
import { closeRead, countInTitle, titled } from "./web-push";
import { NotificationDecision } from "./notification-decision";
import { AppIcon } from "./app-icon";
import { useEffect, useRef, useState } from "react";
import { Bell, Check, Clock, ExternalLink, X, Undo2, MessageCircle, ShieldCheck, Lightbulb, TriangleAlert, CircleCheck, AlarmClock } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { Empty, PageTitle } from "./ui";
import { Answer } from "./answer";
import { InChat } from "./chat-links";
import { openQuestion } from "./service-question";

export type Notice = { id:number; task_id:string|null; title:string; body:string; source_key?:string|null;
  created:string; updated?:string; kind?:string; /** Of a reminder: the key it was made under, which names it in "In Chat & Meet". */ reminder_key?:string|null; origin?:NoticeOrigin;source_current?:boolean; resolved?:boolean; read:boolean; archived:boolean; snoozed_until:string|null; state_revision:number; attention:boolean; proactive:boolean };
export type NoticeOrigin = { kind: 'server_update'|'task'|'service_call'|'project'|'code_run'|'file'|'note'|'inbox_message'|'inbox_draft'|'calendar_event'|'inbox_task'|'infrastructure'|'routine'|'act'|'chat'|'inbox_account'|'service_question'|'household'; id:string; item_id?:string;item_ref?:string;/** A chat with unread messages before the newest: opens at „Neu ab hier“. */new?:boolean;meeting?:string;occurrence?:string;due?:string;starts_at?:string;event_revision?:number;
  // A Mitteilung of a Bestand someone shares with the person: whose it is.
  owner?:string;
  // A Mitteilung of a run of a chat: it is told there, at her question's message or in her own window beside the chat.
  chat?:string;chat_message?:number;
  /** Of a meeting whose set time has come: its body is the meeting's title, the person's own words. */begun?:boolean;
  /** Who is not coming to a meeting, told to who set it: its body is the meeting's title too. */declined?:string;
  /** The day of a repeating meeting that is called off: its body is the program's sentence. */skipped?:string;
  /** When one date of a repeating meeting was moved: its body says from when to when, the program's sentence too. */changed?:string };
// What the server words itself, told apart by the key it gave the notice. What the person or the model wrote stays.
const ownTitle=/^(infrastructure|meeting-recording:|inbox-send:|inbox:(?!mail:)|meeting:|chat:|code-approval:|server-update:|server-backup:|server-restored:|task-approval:|task-problem:|routine\.schedule:|routine\.check|wake\.|acts?:|account-sign-in:|service-question:|password-link:|due:)/;
const ownBody=/^(infrastructure|meeting-recording:|inbox-send:|inbox:notice-problem:|code-approval:|server-update:|server-backup:|server-restored:|task-approval:|task-problem:|task-result:|routine\.schedule:|wake\.|acts?:|account-sign-in:|service-question:|password-link:)/;
const titleSaid=(row:Notice)=>{
  const key=row.source_key??'';
  if(!ownTitle.test(key)&&!(['Neue Nachricht','Dein Auftrag'].includes(row.title)&&/^(inbox|task-result):/.test(key)))return row.title;
  const title=tr(row.title);
  // As in english.rs, this pattern is too short to identify outside a meeting notice.
  const suffix=' ruft an';
  if(row.origin?.meeting&&title===row.title&&title.endsWith(suffix))return tr('{0} ruft an').replace('{0}',()=>title.slice(0,-suffix.length));
  return title;
};
// A chat's or meeting's body is „Von <name>“: too short for a pattern, so only its word is translated.
// A look that fails (`routine.check`): the reason, and below it what the command printed, which stays as printed.
// Update notices and waiting recordings name no thing; their key says that they lead to the updates page or to Drive.
const leads=(row:Notice):Notice['origin']=>/^server-update:/.test(row.source_key??'')?{kind:'server_update',id:''}:/^meeting-recording:/.test(row.source_key??'')?{kind:'file',id:''}:row.origin;
const bodySaid=(row:Notice)=>row.origin?.begun||row.origin?.declined?row.body:row.origin?.skipped||row.origin?.changed?tr(row.body):/^(chat|meeting):/.test(row.source_key??'')?row.body.replace(/^Von(?= )/,()=>tr('Von')):/^routine\.check/.test(row.source_key??'')?row.body.replace(/^.*/,line=>tr(line)):/^inbox:followup_at:/.test(row.source_key??'')?row.body.replace(/Im Verlauf ist inzwischen neue Post\.$/,line=>tr(line)):ownBody.test(row.source_key??'')?tr(row.body):row.body;
export type NoticeDraft = { prompt:string; parent_id:string|null; origin:NoticeOrigin|Record<string,never> };
type Inbox = { items:Notice[]; next:number|null; unread:number };
export function NotificationPreferences() {
  return <div className="form-panel"><h3>{tr('Mitteilungen')}</h3><NotificationDelivery/></div>;
}

export function NotificationBell({ open }: { open:()=>void }) {
  const [unread,setUnread]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    let deadline: ReturnType<typeof setTimeout> | undefined;
    let previous: number | null = null;
    // A browser tab also counts in the background, where its title is what one sees; there an event calls it.
    const poll=async()=>{if(document.hidden&&!titled()||controller.signal.aborted)return;
      try {
        const value=await api<{unread:number;next_change:string|null}>("/notifications/count",undefined,undefined,controller.signal);
        if(controller.signal.aborted)return;
        setUnread(value.unread);clearTimeout(deadline);
        countInTitle(value.unread);void closeRead().catch(()=>undefined);
        if(previous!==null&&previous!==value.unread)invalidateLive("notification.clock");
        previous=value.unread;
        const at=value.next_change?Date.parse(value.next_change):NaN;
        if(Number.isFinite(at))deadline=setTimeout(()=>{invalidateLive("notification.clock");void poll();},Math.max(1000,Math.min(86400000,at-Date.now())));
      }catch{if(!controller.signal.aborted&&!document.hidden)deadline=setTimeout(()=>void poll(),5000);}
    };
    // A chat where many write sends one event for each message: one read a second covers all that came meanwhile.
    const reads=refreshQueue(poll,1000);
    // Shared-calendar rights can change without an account event; recheck only the lean counter.
    reads.request();const stop=liveRefresh(()=>reads.request(),30000,kind=>kind!=="notification.clock"&&(/^(notification|calendar|inbox)\./.test(kind)||kind==="reset"),true);
    document.addEventListener('visibilitychange',poll);
    return ()=>{controller.abort();reads.dispose();stop();clearTimeout(deadline);document.removeEventListener('visibilitychange',poll);countInTitle(0);};
  },[]);
  return <button onClick={open} aria-label={tr("Mitteilungen")+(unread?` · ${unread}`:"")} title={tr("Mitteilungen")} className="notification-bell">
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
};
export function Notifications({ openTask, discuss, openOrigin, canReply, replied, today=false, showAll, view }: NotificationActions & {today?:boolean;showAll?:()=>void;view?:string}) {
  const [items,setItems]=useState<Notice[]>([]),[next,setNext]=useState<string|null>(null),
    [error,setError]=useState(''),[busy,setBusy]=useState(true),[loaded,setLoaded]=useState(false),[query,setQuery]=useState(''),[filter,setFilter]=useState(today?'proactive':view??'open');
  const generation=useRef(0),mutating=useRef(false),replyIntent=useRef({signature:'',key:''});
  const [answer,setAnswer]=useState<{id:number;text:string;revision:number}|null>(null),[decision,setDecision]=useState<Notice|null>(null);
  function changed(fresh:Notice){setItems(old=>[fresh,...old.filter(item=>item.id!==fresh.id)]);}
  useEffect(()=>{if(today)return;const params=new URLSearchParams(location.search),id=params.get('notice');if(!id||!/^\d{1,18}$/.test(id))return;let active=true;void api<Notice>('/notifications/'+id).then(row=>{if(!active)return;changed(row);setFilter(row.resolved?'done':'open');if(params.get('action')==='discuss')void talk(row);else if(params.get('action')==='review'){if(row.origin?.kind==='service_call')setDecision(row);else if(row.kind==='question')setAnswer({id:row.id,text:'',revision:row.state_revision});else void open(row);}}).catch(e=>{if(active)setError((e as Error).message);});return()=>{active=false;};},[]);
  async function load(after='') {
    if(mutating.current)return;
    const run=++generation.current;setBusy(true);
    try {
      const result=await api<{items:Notice[];next:string|null}>('/notifications/feed?'+new URLSearchParams({view:filter,q:query,cursor:after,limit:today?'5':'100'}));
      if(run!==generation.current)return;
      setItems(old=>after?[...old.filter(row=>!result.items.some(fresh=>fresh.id===row.id)),...result.items]:result.items);
      setNext(result.next);setError('');setLoaded(true);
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
  async function talk(row:Notice,question='') {
    await run(async()=>{const draft=await api<NoticeDraft>('/notifications/'+row.id+'/context');await discuss(question?{...draft,prompt:draft.prompt+'\n\n'+question}:draft);});
  }
  async function open(row:Notice) {
    const origin=leads(row);
    if(origin?.kind==='service_call'){setDecision(row);return;}
    // The card opens over this page; her answer resolves the Mitteilung.
    if(origin?.kind==='service_question'){setError('');void openQuestion(origin.id).then(()=>load()).catch(e=>setError((e as Error).message));return;}
    await run(async()=>{
      if(origin?.kind||origin?.chat)await openOrigin(origin,row.id);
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
    return (filter==='history'?row.archived:!row.archived&&(filter==='done'?row.resolved:!row.resolved&&
       (filter==='later'?later:!later&&(filter!=='attention'||row.attention||['question','decision','problem'].includes(row.kind??''))&&(filter!=='proactive'||row.proactive))));
  }).sort((a,b)=>Date.parse(b.updated??b.created)-Date.parse(a.updated??a.created));
  return <section className={'notification-center'+(today?' today-results':'')}>
    {today?<div className="section-title"><h2>{tr('Für dich vorbereitet')}</h2><button className="text-button" onClick={showAll}>{tr('Alle Mitteilungen')}<ExternalLink size={15}/></button></div>:<>
    <PageTitle title={tr('Mitteilungen')} eyebrow={tr('DEIN DIREKTER DRAHT ZU LUMEN')}/>
    <p className="notification-intro">{tr('Ergebnisse, Rückfragen und nächste Schritte. Alles bleibt mit seinem Zusammenhang verbunden.')}</p>
    <div className="notification-toolbar">
      <input aria-label={tr('Mitteilungen durchsuchen')} placeholder={tr('Mitteilungen durchsuchen …')} value={query} onChange={e=>setQuery(e.target.value)}/>
      <button className="secondary" disabled={busy} onClick={()=>void load()}>{tr('Aktualisieren')}</button>
    </div>
    <div className="notification-filters" role="group" aria-label={tr('Mitteilungsansicht')}>
      {[["open","Offen"],["attention","Braucht dich"],["proactive","Proaktiv"],["later","Später"],["done","Erledigt"],["history","Verlauf"]].map(([key,label])=>
        <button key={key} className={filter===key?'active':''} aria-pressed={filter===key} onClick={()=>setFilter(key)}>{tr(label)}</button>)}
    </div></>}
    {error&&<p className="error" role="alert">{error}<button onClick={()=>void load()} disabled={busy}>{tr('Erneut versuchen')}</button></p>}
    {!error&&!shown.length&&<Empty icon={Bell} title={!loaded?tr('Ergebnisse werden geladen …'):tr(filter==='done'?'Noch keine erledigten Mitteilungen.':'Hier ist gerade alles ruhig.')} text={loaded?tr('Lumen meldet sich hier, wenn es etwas für dich gibt.'):tr('Die letzte Prüfung wird abgerufen.')}/>}
    <div className="notification-cards" aria-busy={busy}>
      {shown.map(row=>{
        const intent=intents[row.kind??'']??intents.message,Icon=intent.icon;
        return <article key={row.id} className={'notification-card '+(!row.read?'unread':'')}>
          <div className="notification-meta"><span className="notification-intent"><Icon size={18}/>{tr(intent.label)}
            {row.proactive&&<span>· {tr('Proaktiv')}</span>}{row.resolved&&<span>· {tr('Erledigt')}</span>}{!row.read&&<b>{tr('Neu')}</b>}</span>
            <time dateTime={row.updated??row.created}>{new Date(row.updated??row.created).toLocaleString(locale())}</time>
            <button aria-label={tr(row.archived?'Wiederherstellen':'Mitteilung schließen')} disabled={busy} onClick={()=>void change(row,{archived:!row.archived})}>{row.archived?<Undo2 size={18}/>:<X size={18}/>}</button>
          </div>
          <h2>{titleSaid(row)}</h2>{row.body&&<Answer text={bodySaid(row)}/>}{row.source_current===false&&<p className="muted">{tr("Die ursprünglichen Inhalte werden nicht mehr angezeigt.")}</p>}
          {row.kind==='reminder'&&row.reminder_key&&<InChat closed share={false} kind="reminder" id={row.reminder_key} title={row.title}/>}
          <div className="notification-actions">
            {row.kind==='question'?<button className="primary" disabled={busy} onClick={()=>setAnswer(answer?.id===row.id?answer:{id:row.id,text:'',revision:row.state_revision})}><MessageCircle size={17}/>{tr('Antworten')}</button>:
             (row.task_id||leads(row)?.kind)&&<button className="primary" disabled={busy} onClick={()=>void open(row)}><ExternalLink size={17}/>{tr(row.origin?.kind==='inbox_account'?(row.source_key==='account-sign-in:google-moved'?'Neu verbinden':'Neu anmelden'):intent.action)}</button>}
            {row.kind!=='question'&&<button className="secondary" disabled={busy||row.source_current===false} onClick={()=>void talk(row)}><MessageCircle size={17}/>{tr('Mit Lumen besprechen')}</button>}
            {row.kind!=='question'&&<button className="secondary" disabled={busy||row.source_current===false} onClick={()=>void talk(row,tr('Warum zeigst du mir das?'))}>{tr('Warum?')}</button>}
            {!row.archived&&row.kind!=='decision'&&<button className="secondary" disabled={busy||row.source_current===false} onClick={()=>void change(row,{resolved:!row.resolved})}><CircleCheck size={17}/>{tr(row.resolved?'Wieder öffnen':'Erledigen')}</button>}
          </div>
          {answer?.id===row.id&&<form className="notification-reply" onSubmit={e=>{e.preventDefault();void reply(row);}}>
            <label htmlFor={'notice-answer-'+row.id}>{tr('Deine Antwort')}</label>
            <textarea id={'notice-answer-'+row.id} rows={3} autoFocus value={answer.text} disabled={busy} onChange={e=>setAnswer({...answer,text:e.target.value})}/>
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
