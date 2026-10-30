import { useEffect, useMemo, useRef, useState, lazy, Suspense } from "react";
import { Archive, AtSign, CalendarDays, Clock, ContactRound, Hourglass, ListFilter, ListTodo, Mail, Plus, RefreshCw, Send, Settings2, ShieldCheck, Star, Trash2, Workflow } from "lucide-react";
import { CalendarView } from "./calendar";
import { readAppRoute, type AppRoute } from "./app-routes";
import { api } from "./api";
import { tr } from "./i18n";
import { Empty } from "./ui";
import { AppIcon } from "./app-icon";
import { LumenHalo } from "./lumen-halo";
import { InboxContacts } from "./inbox-contacts";
const InboxTaskAutomation=lazy(()=>import("./inbox-task-automation").then(m=>({default:m.InboxTaskAutomation})));
const InboxRules=lazy(()=>import("./inbox-rules").then(m=>({default:m.InboxRules})));
import { InboxPreferences } from "./inbox-preferences";
import { InboxAccounts, type InboxAccount } from "./inbox-accounts";
import { InboxMessageCache } from "./inbox-cache";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import { InboxMail, type InboxMessage } from "./inbox-mail";
import { InboxDrafts } from "./inbox-drafts";
import type { ComposeIntent, MailDraft, MailComposerHandle } from "./inbox-composer";
import { InboxChat, type InboxScope } from "./inbox-chat";
import "./inbox.css";
import {InboxOfflinePanel} from "./inbox-offline-panel";

const mailViews = [
          {id:"inbox",label:"Posteingang",icon:Mail}, {id:"favorites",label:"Favoriten",icon:Star},
          {id:"later",label:"Später",icon:Clock}, {id:"waiting",label:"Warten auf Antwort",icon:Hourglass},
          {id:"drafts",label:"Entwürfe",icon:ShieldCheck}, {id:"scheduled",label:"Geplant",icon:Clock},
          {id:"sent",label:"Gesendet",icon:Send}, {id:"outbox",label:"Versandverlauf",icon:Send}, {id:"archive",label:"Archiv",icon:Archive},
          {id:"spam",label:"Spam",icon:Mail}, {id:"trash",label:"Papierkorb",icon:Trash2},
];

export function Inbox({ userId,canCreate, admin, onDirty, embedded = false, initial, onNavigate }: {
  userId?:string;canCreate: boolean; admin: boolean; onDirty: (dirty: boolean) => void; embedded?: boolean; initial?:{id:string;kind:string;task?:string;occurrence?:string}|null; onNavigate?:(jump:AppRoute["jump"])=>void;
}) {
  const route=initial===undefined?readAppRoute().jump:initial;
  const resolvedRef=useRef<string|null>(null);
  const chatToggle=useRef<HTMLButtonElement>(null);
  const contactRef=route?.kind==="inbox_contact"?route.id:null;
  useEffect(()=>{if(contactRef)setArea("contacts");},[contactRef]);
  const calendarRef=["calendar","calendar_event"].includes(route?.kind||"")?route?.id:null,eventRef=route?.kind==="calendar_event"?route.task:null;
  useEffect(()=>{if(calendarRef)setArea("calendar");},[calendarRef,eventRef]);
  const [messageRef,setMessageRef]=useState<string|null>(null);
  const mailRef=route?.kind==="inbox_message"?route.id:null;
  useEffect(()=>{
    if(!mailRef||resolvedRef.current===mailRef)return;
    const c=new AbortController();void api<InboxMessage>("/inbox/messages/"+mailRef+"/reference",undefined,undefined,c.signal).then(m=>{
      if(!c.signal.aborted){resolvedRef.current=mailRef;setAccount(m.account_id);setArea("mail");setBox("inbox");setMessageRef(mailRef);}
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();
  },[mailRef]);
  function selectedMessage(id:string|null){resolvedRef.current=id;setMessageRef(id);onNavigate?.(id?{id,kind:"inbox_message"}:null);}
  const [accounts, setAccounts] = useState<InboxAccount[]>([]), [account, setAccount] = useState("");
  const mailCache=useMemo(()=>new InboxMessageCache(),[account]),imageCache=useMemo(()=>new PhotoThumbnailCache(),[account]);
  useEffect(()=>()=>{mailCache.clear();imageCache.clear();},[mailCache,imageCache]);
  const [ruleTemplate,setRuleTemplate]=useState('');
  const [area, setArea] = useState(() => {const value=new URLSearchParams(location.search).get("area");return ["calendar","tasks","contacts","rules","accounts","preferences"].includes(value||"")?value!:"mail";}), [box, setBox] = useState("inbox");
  const [offlineTrigger,setOfflineTrigger]=useState(0);
  const [chatDirty,setChatDirty]=useState(false),[context,setContext]=useState<InboxScope|null>(null),[pane,setPane]=useState("Inhalt"),[chatOpen,setChatOpen]=useState(false);
  const [inboxPrompt,setInboxPrompt]=useState<{id:string;prompt:string;resource?:string}|null>(null),[contactRefresh,setContactRefresh]=useState(0);
  const [intent, setIntent] = useState<ComposeIntent | null>(null),[composeDraft,setComposeDraft]=useState<MailDraft|null>(null);
  const composerController=useRef<MailComposerHandle|null>(null);
  const [ruleSeed,setRuleSeed]=useState<InboxMessage|null>(null);
  const [material, setMaterial] = useState<{kind:"task"|"event";message:InboxMessage}|null>(null);
  const [sectionDirty, setSectionDirty] = useState(false), [mailBusy, setMailBusy] = useState(false), [detail, setDetail] = useState(false), [error, setError] = useState("");
  const dirty = sectionDirty || chatDirty;
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => {
    const leave = (e: BeforeUnloadEvent) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", leave); return () => window.removeEventListener("beforeunload", leave);
  }, [dirty]);
  async function refresh() {
    const [a,p] = await Promise.all([api<InboxAccount[]>("/inbox/accounts"),api("/inbox/preferences")]); setAccounts(a);
    setAccount(old => a.some(v => v.id === old) ? old : a.some(v=>v.id===p.default_account)?p.default_account:a[0]?.id || "");
  }
  useEffect(() => { void refresh().catch(e => setError(e.message)); }, []);
  function compose(values: Partial<ComposeIntent> = {}) {
    if (!accounts.length) { setArea("accounts"); return; }
    const next={...values,id:values.id||crypto.randomUUID(),account_id:values.account_id||account,token:crypto.randomUUID()};
    const show=(reference?:InboxMessage)=>{
      setIntent(next);setComposeDraft(values.revision?values as MailDraft:null);setArea("mail");setDetail(true);
      if(reference){setAccount(reference.account_id);setBox("inbox");setMessageRef(reference.reference_id);resolvedRef.current=reference.reference_id;onNavigate?.({id:reference.reference_id,kind:"inbox_message"});}
      else{setBox("drafts");onNavigate?.({id:next.id,kind:"inbox_draft"});}
    };
    if(values.source_id)void api<InboxMessage>("/inbox/messages/"+values.source_id+"/reference").then(show).catch(()=>show());
    else show();
  }
  function closeCompose(){setIntent(null);setComposeDraft(null);if(box==="drafts"){selectedMessage(null);setBox("inbox");}setSectionDirty(false);}
  const draftRef=route?.kind==="inbox_draft"?route.id:null;
  useEffect(()=>{if(!draftRef||intent?.id===draftRef)return;const c=new AbortController();void api<MailDraft>("/inbox/drafts/"+draftRef,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)compose(value);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[draftRef,accounts.length]);
  const drafting = (!!intent&&box==="drafts") || ["drafts", "scheduled", "outbox"].includes(box) || (box === "sent" && !accounts.find(a => a.id === account)?.preferences.sent_folder);
  const ownChat=area!=="mail"||drafting;
  const chatAvailable=area!=="mail"||(drafting?!!composeDraft:detail);
  function closeChat(){setChatOpen(false);chatToggle.current?.focus({preventScroll:true});}
  return <div className="inbox-app" data-view={area} data-detail={detail}>
    <header className="li-header"><AppIcon name="inbox" size={32}/><h1>Lumen Inbox</h1><InboxOfflinePanel trigger={offlineTrigger} userId={userId} disabled={dirty||mailBusy}/><button ref={chatToggle} className="li-chat-toggle" disabled={!chatAvailable} aria-expanded={chatOpen&&chatAvailable} aria-controls="inbox-lumen-chat" onClick={()=>{setChatOpen(v=>!v);setPane("Lumen");}}><LumenHalo/>{tr(chatOpen&&chatAvailable?"Lumen ausblenden":"Mit Lumen")}</button></header>
    <div className="li-shell"><nav className="li-nav" aria-label={tr("Inbox-Bereiche")}>
      <button className="primary li-new-message" disabled={dirty || mailBusy || !canCreate} onClick={() => compose()}><Plus size={17}/>{tr("Neue Nachricht")}</button>
      <div className="li-area-links">{[
        { id:"mail", label:"Post", icon:Mail }, { id:"calendar", label:"Kalender", icon:CalendarDays },
        { id:"tasks", label:"Aufgaben", icon:ListTodo }, { id:"contacts", label:"Kontakte", icon:ContactRound },
        { id:"rules", label:"Regeln", icon:ListFilter }, { id:"accounts", label:"Konten", icon:AtSign },
        { id:"preferences", label:"Einstellungen", icon:Settings2 },
      ].map(({ id, label, icon:Icon }) => <button key={id} disabled={dirty || mailBusy} aria-pressed={area===id} onClick={() => { setIntent(null);setComposeDraft(null);setRuleSeed(null);setRuleTemplate('');setArea(id); setMaterial(null);setMessageRef(null);selectedMessage(null); }}><Icon size={17}/>{tr(label)}</button>)}</div>
      {area==="mail" && <div className="li-mailboxes"><label>{tr("Mailkonto")}<select value={account} disabled={dirty || mailBusy} onChange={e => {setMessageRef(null);setAccount(e.target.value);}}><option value="">{tr("Konto auswählen")}</option>{accounts.map(a => <option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>
        <label className="li-mailbox-select">{tr("Postansicht")}<select value={box} disabled={dirty || mailBusy} onChange={e=>{setIntent(null);setComposeDraft(null);selectedMessage(null);setBox(e.target.value);}}>{mailViews.map(({id,label})=><option key={id} value={id}>{tr(label)}</option>)}</select></label>
        {mailViews.map(({id,label,icon:Icon}) => <button key={id} disabled={dirty || mailBusy} aria-pressed={box===id} onClick={() => { setIntent(null);setComposeDraft(null);selectedMessage(null); setBox(id); }}><Icon size={16}/>{tr(label)}</button>)}
      </div>}
    </nav><section className="li-stage">
      {ownChat&&chatOpen&&<div className="li-chat-pane-switch"><button aria-pressed={pane==="Inhalt"} onClick={()=>setPane("Inhalt")}>{tr("Inhalt")}</button><button aria-pressed={pane==="Lumen"} onClick={()=>setPane("Lumen")}>Lumen</button></div>}
      <div className={ownChat?"li-with-chat":""} data-pane={chatOpen?pane:"Inhalt"} data-chat-open={chatOpen}><fieldset className="li-area-content" disabled={ownChat&&chatDirty}>
      {error && <p role="alert" className="error">{error}</p>}
      {area==="mail" && (drafting
        ? <InboxDrafts userId={userId} key={account + ":drafts"} accounts={accounts} account={account} view={box==="outbox"?"sent":box} intent={intent} canCreate={canCreate&&!chatDirty} onDirty={setSectionDirty} onDetail={setDetail} closeIntent={closeCompose} onCompose={compose} onSaved={setComposeDraft} controller={composerController}/>
        : <InboxMail userId={userId} key={account} mailCache={mailCache} images={imageCache} account={accounts.find(a=>a.id===account)} initialReference={messageRef} box={box} embedded={embedded} canCreate={canCreate} chatOpen={chatOpen} closeChat={closeChat} onCompose={compose} onDetail={setDetail} onBusy={setMailBusy} onSelected={selectedMessage} onDirty={setSectionDirty} intent={intent} accounts={accounts} closeIntent={closeCompose} onSaved={setComposeDraft} controller={composerController} onAccounts={()=>setArea("accounts")} onMaterial={(kind,message)=>{if(kind==='rule'){setRuleTemplate('');setRuleSeed(message);setArea('rules');return;}setMaterial({kind,message});setArea(kind==="task"?"tasks":"calendar");}}/>)}
      {area==="calendar" && <CalendarView onAutomation={()=>{setRuleSeed(null);setRuleTemplate("meeting_brief");setArea("rules");}} onOffline={()=>setOfflineTrigger(v=>v+1)} key={userId||"active-inbox"} userId={userId} onAccounts={()=>setArea("accounts")} onCompose={compose} onSettings={()=>setArea("preferences")} initial={calendarRef?{calendar:calendarRef,...(eventRef?{event:eventRef,occurrence:route?.occurrence}:{})}:undefined} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} source={material?.kind==="event"?material.message:undefined}/>}
      {area==="tasks" && <InboxTasks canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} source={material?.kind==="task"?material.message:undefined}/>}
      {area==="contacts" && <InboxContacts initialId={contactRef} refreshKey={contactRefresh} onSelect={id=>onNavigate?.(id?{id,kind:"inbox_contact"}:null)} assist={(prompt,resource)=>{setInboxPrompt({id:crypto.randomUUID(),prompt,resource});setChatOpen(true);setPane("Lumen");}} accounts={accounts} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} compose={email=>compose({recipients:[email]})}/>}
      {area==="rules" && <Suspense fallback={<p role="status">{tr("Regeln werden geladen …")}</p>}><InboxRules initialTemplate={ruleTemplate} key={ruleSeed?.reference_id||ruleTemplate||'list'} initial={ruleSeed} accounts={accounts} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext}/></Suspense>}
      {area==="accounts" && <InboxAccounts accounts={accounts} refresh={refresh} admin={admin} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext}/>}
      {area==="preferences" && <InboxPreferences accounts={accounts} onDirty={setSectionDirty} assist={prompt=>{setInboxPrompt({id:crypto.randomUUID(),prompt});setChatOpen(true);setPane("Lumen");}}/>}
      </fieldset>{ownChat&&(!drafting||composeDraft)&&<InboxChat key={drafting?composeDraft!.id:area+":"+(context?.area===area?context.resource||"":"")} draftPrompt={["contacts","preferences"].includes(area)?inboxPrompt:undefined} onPromptConsumed={()=>setInboxPrompt(null)} onComplete={area==="contacts"?()=>setContactRefresh(v=>v+1):undefined} scope={drafting?{area:"drafts",resource:composeDraft!.id,title:composeDraft!.subject}:context?.area===area?context:{area}} canCreate={canCreate} visible={chatOpen} close={closeChat} onDirty={setChatDirty} beforeSend={drafting?()=>composerController.current!.flush():undefined} applyToMail={drafting&&composeDraft?.state==="pending"?body=>composerController.current?.apply(body):undefined}/>}</div>
    </section></div>
  </div>;
}

type InboxTask = {id:string;operation_id:string;title:string;due:string|null;done:boolean;trashed:boolean;state:'pending'|'ready';revision:number;source_id:string|null};
const emptyTask = () => ({operation_id:crypto.randomUUID(),title:'',body:'',due:'',source_id:null as string|null});

function InboxTasks({canCreate,onDirty,onContext,source}:{canCreate:boolean;onDirty:(value:boolean)=>void;onContext:(scope:InboxScope)=>void;source?:InboxMessage}) {
  const [rows,setRows]=useState<InboxTask[]>([]),[next,setNext]=useState<number|null>(null),[trash,setTrash]=useState(false);
  const [selected,setSelected]=useState<InboxTask|null>(null),[body,setBody]=useState(''),[bodyError,setBodyError]=useState(''),[reading,setReading]=useState(false),[reload,setReload]=useState(0);
  const [editingId,setEditingId]=useState<string|null>(null),[editingRevision,setEditingRevision]=useState(0);
  const [creating,setCreating]=useState(false),[draft,setDraft]=useState(emptyTask),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const alive=useRef(true),pending=useRef(false);
  const [automating,setAutomating]=useState(false),[automationDirty,setAutomationDirty]=useState(false);
  const dirty=automationDirty||creating&&!!(draft.title||draft.body||draft.due);
  useEffect(()=>onContext({area:"tasks",resource:selected?.id,title:selected?.title}),[selected?.id,selected?.title,onContext]);
  useEffect(()=>{if(source){setDraft({...emptyTask(),title:source.subject.slice(0,300),body:(source.body||'').slice(0,12000),source_id:source.reference_id});setCreating(true);}},[source?.reference_id]);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{onDirty(dirty||busy);return()=>onDirty(false);},[dirty,busy,onDirty]);
  async function act(fn:()=>Promise<void>){
    if(pending.current)return;pending.current=true;setBusy(true);setError('');
    try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}
    finally{pending.current=false;if(alive.current)setBusy(false);}
  }
  async function load(value=trash,offset=0){
    const page=await api<{items:InboxTask[];next:number|null}>('/inbox/tasks?trash='+value+'&offset='+offset);
    if(!alive.current)return;
    setTrash(value);setRows(old=>offset?[...old,...page.items]:page.items);setNext(page.next);
    if(!offset)setSelected(old=>old?page.items.find(t=>t.id===old.id)||null:null);
  }
  useEffect(()=>{void act(()=>load(false));},[]);
  useEffect(()=>{
    setBody('');setBodyError('');setReading(false);
    if(!selected||selected.state!=='ready')return;
    const c=new AbortController();setReading(true);
    void api<{body:string}>('/inbox/tasks/'+selected.id+'/content',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setBody(v.body);}).catch(e=>{if(!c.signal.aborted)setBodyError(e.message);}).finally(()=>{if(!c.signal.aborted)setReading(false);});
    return()=>c.abort();
  },[selected?.id,selected?.state,reload]);
  async function change(values:{done?:boolean;trashed?:boolean}){
    if(!selected)return;
    const value=await api<InboxTask>('/inbox/tasks/'+selected.id,{revision:selected.revision,done:selected.done,trashed:selected.trashed,...values},'PATCH');
    if(!alive.current)return;
    setSelected(value);setRows(old=>value.trashed===trash?old.map(t=>t.id===value.id?value:t):old.filter(t=>t.id!==value.id));
  }
  if(automating&&selected)return <Suspense fallback={<p role="status">{tr('Automation wird geladen …')}</p>}><InboxTaskAutomation task={selected} body={body} canCreate={canCreate} onDirty={setAutomationDirty} close={()=>{setAutomating(false);setAutomationDirty(false);}}/></Suspense>;
  return <section aria-label={tr('Persönliche Inbox-Aufgaben')}>
    <p className="muted">{tr('Deine persönlichen Aufgaben. Bei Bedarf hilft Lumen oder ein Ablauf aus Code & Automation.')}</p>
    <div className="inbox-toolbar">
      <div className="segmented" aria-label={tr('Aufgabenansichten')}>
        <button disabled={busy||creating} aria-pressed={!trash} onClick={()=>void act(()=>load(false))}>{tr('Aufgaben')}</button>
        <button disabled={busy||creating} aria-pressed={trash} onClick={()=>void act(()=>load(true))}>{tr('Papierkorb')}</button>
      </div>
      <button disabled={busy||creating} onClick={()=>void act(async()=>{await load();if(selected){const value=await api<InboxTask>('/inbox/tasks/'+selected.id);if(alive.current){setSelected(value);setReload(v=>v+1);}}})}><RefreshCw size={16}/>{tr('Aktualisieren')}</button>
      <button disabled={busy||creating||!canCreate} onClick={()=>{setEditingId(null);setEditingRevision(0);setDraft(emptyTask());setCreating(true);setError('');}}><Plus size={16}/>{tr('Neue Aufgabe')}</button>
    </div>
    {error&&<p className="error" role="alert">{tr(error)}</p>}
    {busy&&<p role="status">{tr('Aufgaben werden gespeichert oder geladen …')}</p>}
    {creating?<section className="panel inbox-compose"><h2>{tr(editingId?'Aufgabe bearbeiten':'Neue Inbox-Aufgabe')}</h2><form onSubmit={event=>{event.preventDefault();void act(async()=>{
      if([...draft.title].length>300)throw Error(tr('Titel: höchstens 300 Zeichen.'));
      if([...draft.body].length>12000||new TextEncoder().encode(draft.body).length>48000)throw Error(tr('Aufgabeninhalt: höchstens 12.000 Zeichen und 48.000 UTF-8-Bytes.'));
      const value=await api<InboxTask>('/inbox/tasks'+(editingId?'/'+editingId:''),{...draft,due:draft.due||null,...(editingId?{revision:editingRevision}:{})},editingId?'PUT':'POST');
      if(!alive.current)return;setDraft(emptyTask());setCreating(false);await load(false);if(alive.current)setSelected(value);
    });}}>
      <label>{tr('Titel der Aufgabe')}<input required maxLength={600} value={draft.title} disabled={busy} onChange={e=>setDraft({...draft,title:e.target.value})}/></label>
      <label>{tr('Aufgabeninhalt')}<textarea rows={6} maxLength={24000} value={draft.body} disabled={busy} onChange={e=>setDraft({...draft,body:e.target.value})}/></label>
      <p className="muted">{tr('Bis zu 12.000 Zeichen. Der Inhalt wird im eingerichteten Speicher für Anwendungsdaten abgelegt. Du kannst ihn später bearbeiten.')}</p>
      <label>{tr('Fällig am (optional)')}<input type="date" value={draft.due} disabled={busy} onChange={e=>setDraft({...draft,due:e.target.value})}/></label>
      <p className="muted">{tr('Bei einem Fehler bleiben deine Eingaben und dieselbe Anlagekennung für einen erneuten Versuch erhalten.')}</p>
      <div className="lc-actions"><button type="submit" disabled={busy||!draft.title.trim()}>{tr('Aufgabe speichern')}</button><button type="button" disabled={busy} onClick={()=>{if(!dirty||confirm(tr('Ungespeicherte Eingaben verwerfen? Eine bereits bestätigte Serveranlage bleibt erhalten.'))){setDraft(emptyTask());setCreating(false);setError('');}}}>{tr('Verwerfen')}</button></div>
    </form></section>:<div className="inbox-columns">
      <section className="panel inbox-list"><h2>{tr(trash?'Papierkorb':'Deine Aufgaben')}</h2>
        {!rows.length&&<p>{tr(trash?'Keine Aufgaben im Papierkorb.':'Noch keine persönlichen Inbox-Aufgaben.')}</p>}
        {rows.map(t=><button disabled={busy} className={'inbox-message'+(selected?.id===t.id?' active':'')} aria-pressed={selected?.id===t.id} key={t.id} onClick={()=>setSelected(t)}><strong>{t.title}</strong><span>{tr(t.state==='pending'?'Anlage unvollständig':t.done?'Erledigt':'Offen')}{t.due?' · '+t.due:''}</span></button>)}
        {next!==null&&<button disabled={busy} onClick={()=>void act(()=>load(trash,next))}>{tr('Mehr laden')}</button>}
        <p className="muted">{tr('Bis zu 500 Aufgaben einschließlich Papierkorb und begonnener Anlagen. Wiederholungen legen keine zweite Aufgabe an.')}</p>
      </section>
      <section className="panel inbox-reading" aria-label={tr('Aufgabendetails')}>
        {selected?<><h2>{selected.title}</h2><p role="status">{tr(selected.trashed?'Im Papierkorb':selected.state==='pending'?'Anlage unvollständig':selected.done?'Erledigt':'Offen')}</p>
          {selected.source_id&&<p className="li-notice">{tr('Aus einer Mail erstellt. Der Text ist eine Kopie.')} <a href={'/?app=inbox&mail='+selected.source_id}>{tr('Originalmail öffnen')}</a></p>}
          {selected.due&&<p>{tr('Fällig am')}: {selected.due}</p>}
          {selected.state==='pending'&&<p>{tr('Die Anlage wurde noch nicht abgeschlossen. Wiederhole den ursprünglichen Speichervorgang mit unveränderten Eingaben. Die Kennung bleibt reserviert.')}</p>}
          {reading?<p role="status">{tr('Aufgabeninhalt wird geladen …')}</p>:bodyError?<p className="error" role="alert">{tr(bodyError)} <button onClick={()=>setReload(v=>v+1)}>{tr('Erneut laden')}</button></p>:selected.state==='ready'&&<div className="inbox-body">{body||tr('Ohne weiteren Inhalt.')}</div>}
          {selected.state==='ready'&&!selected.trashed&&<section className="li-task-automation-start"><div><h3><Workflow size={17}/>{tr('Mit einer Automation erledigen')}</h3><p className="muted">{tr('Auslöser, Bedingungen und Aktionen mit den Bausteinen aus Lumen Code verbinden.')}</p></div><button disabled={!canCreate||busy||reading||!!bodyError} onClick={()=>setAutomating(true)}>{tr('Automatisieren')}</button></section>}
          <div className="lc-actions">{selected.state==='ready'&&!selected.trashed&&<button disabled={busy||reading||!!bodyError} onClick={()=>{setEditingId(selected.id);setEditingRevision(selected.revision);setDraft({operation_id:crypto.randomUUID(),title:selected.title,body,due:selected.due||'',source_id:selected.source_id});setCreating(true);}}>{tr('Bearbeiten')}</button>}{selected.state==='ready'&&!selected.trashed&&<button disabled={busy} onClick={()=>void act(()=>change({done:!selected.done}))}>{tr(selected.done?'Als offen markieren':'Als erledigt markieren')}</button>}
            <button disabled={busy} onClick={()=>{if(selected.trashed||confirm(tr('Diese Aufgabe in den Papierkorb verschieben? Inhalt und Fälligkeit bleiben erhalten.')))void act(()=>change({trashed:!selected.trashed}));}}>{tr(selected.trashed?'Wiederherstellen':'In den Papierkorb')}</button></div>
          <p className="muted">{tr('Aufgaben im Papierkorb bleiben erhalten und lassen sich wiederherstellen. Wiederherstellen führt nichts aus.')}</p>
        </>:<Empty icon={Mail} title={tr('Eine Aufgabe auswählen')} text={tr('Hier findest du Inhalt, Fälligkeit und Status deiner persönlichen Aufgabe.')}/>}</section>
    </div>}
  </section>;
}
