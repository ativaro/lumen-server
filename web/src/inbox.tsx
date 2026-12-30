import { useEffect, useMemo, useRef, useState, Suspense } from "react";
import { Archive, AtSign, CalendarDays, ChevronDown, ChevronRight, Clock, ContactRound, Download, Hourglass, ListFilter, ListTodo, Mail, Plus, Send, Settings2, ShieldCheck, SlidersHorizontal, Star, Trash2 } from "lucide-react";
import { CalendarView } from "./calendar";
import { readAppRoute, type AppRoute } from "./app-routes";
import { api } from "./api";
import { tr } from "./i18n";
import { AppIcon } from "./app-icon";
import { LumenHalo } from "./lumen-halo";
import { InboxContacts } from "./inbox-contacts";
const InboxTasks=later(()=>import("./inbox-tasks").then(m=>({default:m.InboxTasks})));
const InboxRules=later(()=>import("./inbox-rules").then(m=>({default:m.InboxRules})));
import { InboxPreferences } from "./inbox-preferences";
import { InboxAccounts, type InboxAccount } from "./inbox-accounts";
import { movedAway } from "./inbox-provider-settings";
import { InboxMessageCache } from "./inbox-cache";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import { InboxMail, type InboxMessage } from "./inbox-mail";
import { InboxDrafts } from "./inbox-drafts";
import type { ComposeIntent, MailDraft, MailComposerHandle } from "./inbox-composer";
import { InboxChat, type InboxScope } from "./inbox-chat";
import "./inbox.css";
import {InboxOfflinePanel} from "./inbox-offline-panel";
import { later } from "./ui";
import { liveRefresh } from "./live-refresh";

// The first four are always in view; the rest wait under "Weitere Ordner".
const mainViews = [
          {id:"inbox",label:"Posteingang",icon:Mail}, {id:"drafts",label:"Entwürfe",icon:ShieldCheck},
          {id:"sent",label:"Gesendet",icon:Send}, {id:"archive",label:"Archiv",icon:Archive},
], moreViews = [
          {id:"favorites",label:"Favoriten",icon:Star}, {id:"later",label:"Später",icon:Clock}, {id:"waiting",label:"Warten auf Antwort",icon:Hourglass},
          {id:"scheduled",label:"Geplant",icon:Clock}, {id:"outbox",label:"Versandverlauf",icon:Send},
          {id:"spam",label:"Spam",icon:Mail}, {id:"trash",label:"Papierkorb",icon:Trash2},
], mailViews = [...mainViews, ...moreViews];
const areas = [
        { id:"mail", label:"Post", icon:Mail }, { id:"calendar", label:"Kalender", icon:CalendarDays },
        { id:"tasks", label:"Aufgaben", icon:ListTodo }, { id:"contacts", label:"Kontakte", icon:ContactRound },
], setup = [
        { id:"rules", label:"Regeln", icon:ListFilter }, { id:"accounts", label:"Konten", icon:AtSign },
        { id:"preferences", label:"Einstellungen", icon:Settings2 },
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
  const taskRef=route?.kind==='inbox_task'?route.id:null;
  useEffect(()=>{if(taskRef)setArea('tasks');},[taskRef]);
  const [ruleTemplate,setRuleTemplate]=useState(''),[ruleOpen,setRuleOpen]=useState('');
  const [contacts,setContacts] = useState<string>();
  const [area, setArea] = useState(() => {const value=new URLSearchParams(location.search).get("area");return ["calendar","tasks","contacts","rules","accounts","preferences"].includes(value||"")?value!:"mail";}), [box, setBox] = useState("inbox");
  const [offlineTrigger,setOfflineTrigger]=useState(0),[moreFolders,setMoreFolders]=useState(false);
  const [chatDirty,setChatDirty]=useState(false),[context,setContext]=useState<InboxScope|null>(null),[pane,setPane]=useState("Inhalt"),[chatOpen,setChatOpen]=useState(false);
  const [inboxPrompt,setInboxPrompt]=useState<{id:string;prompt:string;resource?:string}|null>(null),[contactRefresh,setContactRefresh]=useState(0);
  const [intent, setIntent] = useState<ComposeIntent | null>(null),[composeDraft,setComposeDraft]=useState<MailDraft|null>(null);
  const composerController=useRef<MailComposerHandle|null>(null);
  const [ruleSeed,setRuleSeed]=useState<InboxMessage|null>(null);
  const [material, setMaterial] = useState<{kind:"task"|"event";message:InboxMessage}|null>(null);
  const [sectionDirty, setSectionDirty] = useState(false), [mailBusy, setMailBusy] = useState(false), [detail, setDetail] = useState(false), [error, setError] = useState("");
  const dirty = sectionDirty || chatDirty;
  // Where a connected account has to be signed in anew: from a notice, a push or the note above the mail.
  const [login,setLogin]=useState<{id:string;store:string}|null>(null);
  function signInAgain(id:string,store:string){
    // Contacts have no account here: their sign-in is the chosen connection's own.
    if(store==="contacts"){location.replace("/?app=settings&section=connections&connection="+encodeURIComponent(id));return;}
    go("accounts");setLogin({id,store});
  }
  useEffect(()=>{if(route?.kind==="inbox_account")signInAgain(route.id,route.task||"mail");},[route?.kind,route?.id,route?.task]);
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => {
    const leave = (e: BeforeUnloadEvent) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", leave); return () => window.removeEventListener("beforeunload", leave);
  }, [dirty]);
  async function refresh() {
    // The preferences only preselect the default account, so they never hold back the accounts. One more try covers a
    // single failure; after a second one the first account is preselected and the preferences page reports the error.
    const preferences = () => api("/inbox/preferences");
    const [a,p] = await Promise.all([api<InboxAccount[]>("/inbox/accounts"),preferences().catch(preferences).catch(()=>null)]); setAccounts(a);
    if(p)setContacts(p.contact_service_id);
    setAccount(old => a.some(v => v.id === old) ? old : a.some(v=>v.id===p?.default_account)?p.default_account:a[0]?.id || "");
  }
  useEffect(() => { void refresh().catch(e => setError(e.message)); }, []);
  // A sign-in that ends, or is renewed on another device, comes with a notice: the note above the mail follows it.
  useEffect(()=>liveRefresh(()=>{if(!document.hidden)void refresh().catch(()=>{});},300000,kind=>kind.startsWith("notification.")),[]);
  function compose(values: Partial<ComposeIntent> = {}) {
    if (!accounts.length) { setArea("accounts"); return; }
    const wanted=values.account_id||account;
    const next={...values,id:values.id||crypto.randomUUID(),account_id:accounts.some(a=>a.id===wanted)?wanted:accounts[0].id,token:crypto.randomUUID()};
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
  const chatAvailable=area!=="mail"||(drafting?!!composeDraft||!!intent:detail);
  // Lumen needs a draft to talk about: with the chat open, an untouched new mail is saved after all.
  useEffect(()=>{if(drafting&&chatOpen&&intent&&!composeDraft)void composerController.current?.flush().catch(()=>{});},[drafting,chatOpen,intent,composeDraft]);
  function closeChat(){setChatOpen(false);chatToggle.current?.focus({preventScroll:true});}
  function go(id:string){ setIntent(null);setComposeDraft(null);setRuleSeed(null);setRuleTemplate('');setRuleOpen('');setArea(id); setMaterial(null);setMessageRef(null);selectedMessage(null); }
  function toggleChat(){setChatOpen(v=>!v);setPane("Lumen");}
  const folders=moreFolders||moreViews.some(v=>v.id===box);
  const folder=({id,label,icon:Icon}:typeof mailViews[number])=><button key={id} disabled={dirty || mailBusy} aria-pressed={box===id} onClick={() => { setIntent(null);setComposeDraft(null);selectedMessage(null); setBox(id); }}><Icon size={16}/>{tr(label)}</button>;
  return <div className="inbox-app" data-view={area} data-detail={detail}>
    <header className="li-header"><AppIcon name="inbox" size={32}/><h1>Lumen Inbox</h1>
      <div className="li-area-links" role="group" aria-label={tr("Inbox-Bereiche")}>{areas.map(({ id, label, icon:Icon }) => <button key={id} disabled={dirty || mailBusy} aria-pressed={area===id} onClick={() => go(id)}><Icon size={17}/>{tr(label)}</button>)}</div>
      {(area!=="mail"||drafting)&&<button ref={chatToggle} className="li-chat-toggle" disabled={!chatAvailable} aria-expanded={chatOpen&&chatAvailable} aria-controls="inbox-lumen-chat" onClick={toggleChat}><LumenHalo/>{tr(chatOpen&&chatAvailable?"Lumen ausblenden":"Mit Lumen")}</button>}
      <details className="li-setup" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false;}} onKeyDown={e=>{if(e.key==="Escape"){e.preventDefault();e.currentTarget.open=false;e.currentTarget.querySelector("summary")?.focus();}}}>
        <summary aria-current={setup.some(v=>v.id===area)?"page":undefined}><SlidersHorizontal size={17}/>{tr("Einrichten")}<ChevronDown size={14}/></summary>
        <div className="li-message-menu" onClick={e=>{if((e.target as HTMLElement).closest("button"))(e.currentTarget.parentElement as HTMLDetailsElement).open=false;}}>
          {setup.map(({ id, label, icon:Icon }) => <button key={id} disabled={dirty || mailBusy} aria-pressed={area===id} onClick={() => go(id)}><Icon size={17}/>{tr(label)}</button>)}
          {userId&&<button disabled={dirty||mailBusy} onClick={()=>setOfflineTrigger(v=>v+1)}><Download size={17}/>{tr("Offline lesen …")}</button>}
        </div>
      </details><InboxOfflinePanel trigger={offlineTrigger} userId={userId}/></header>
    <div className="li-shell" data-nav={area==="mail"}>{area==="mail"&&<nav className="li-nav" aria-label={tr("Mailordner")}>
      <button className="primary li-new-message" disabled={dirty || mailBusy || !canCreate} onClick={() => compose()}><Plus size={17}/>{tr("Neue Nachricht")}</button>
      <div className="li-mailboxes">
        <label className="li-mailbox-select">{tr("Postansicht")}<select value={box} disabled={dirty || mailBusy} onChange={e=>{setIntent(null);setComposeDraft(null);selectedMessage(null);setBox(e.target.value);}}>{mailViews.map(({id,label})=><option key={id} value={id}>{tr(label)}</option>)}</select></label>
        {mainViews.map(folder)}
        <button className="li-more-folders" disabled={dirty || mailBusy} aria-expanded={folders} onClick={()=>{if(folders&&moreViews.some(v=>v.id===box)){setIntent(null);setComposeDraft(null);selectedMessage(null);setBox("inbox");}setMoreFolders(!folders);}}>{folders?<ChevronDown size={16}/>:<ChevronRight size={16}/>}{tr("Weitere Ordner")}</button>
        {folders&&moreViews.map(folder)}
      </div>
      <label className="li-account">{tr("Mailkonto")}<select value={account} disabled={dirty || mailBusy} onChange={e => {setMessageRef(null);setAccount(e.target.value);}}><option value="">{tr("Konto auswählen")}</option>{accounts.map(a => <option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>
    </nav>}<section className="li-stage">
      {ownChat&&chatOpen&&<div className="li-chat-pane-switch"><button aria-pressed={pane==="Inhalt"} onClick={()=>setPane("Inhalt")}>{tr("Inhalt")}</button><button aria-pressed={pane==="Lumen"} onClick={()=>setPane("Lumen")}>Lumen</button></div>}
      <div className={ownChat?"li-with-chat":""} data-pane={chatOpen?pane:"Inhalt"} data-chat-open={chatOpen}><fieldset className="li-area-content" disabled={ownChat&&chatDirty}>
      {error && <p role="alert" className="error">{error}</p>}
      {area!=="accounts"&&accounts.filter(a=>a.sign_in_ended).map(a=><div key={a.id} className="li-notice" role="alert"><p><strong>{a.title}</strong> · {tr(movedAway(a)?"Google wird jetzt anders verbunden. Lumen holt hier nichts mehr ab; alles Gespeicherte bleibt erhalten.":"Die Anmeldung wurde beendet. Dieses Postfach wird erst nach einer neuen Anmeldung wieder abgeglichen.")}</p><button className="primary" disabled={dirty||mailBusy} onClick={()=>signInAgain(a.id,"mail")}>{tr(movedAway(a)?"Neu verbinden":"Neu anmelden")}</button></div>)}
      {area==="mail" && (drafting
        ? <InboxDrafts userId={userId} key={account + ":drafts"} accounts={accounts} account={account} view={box==="outbox"?"sent":box} intent={intent} canCreate={canCreate&&!chatDirty} onDirty={setSectionDirty} onDetail={setDetail} closeIntent={closeCompose} onCompose={compose} onSaved={setComposeDraft} controller={composerController}/>
        : <InboxMail userId={userId} key={account} mailCache={mailCache} images={imageCache} account={accounts.find(a=>a.id===account)} initialReference={messageRef} box={box} embedded={embedded} canCreate={canCreate} chatOpen={chatOpen} closeChat={closeChat} toggleChat={toggleChat} onCompose={compose} onDetail={setDetail} onBusy={setMailBusy} onSelected={selectedMessage} onDirty={setSectionDirty} intent={intent} accounts={accounts} closeIntent={closeCompose} onSaved={setComposeDraft} controller={composerController} onAccounts={()=>setArea("accounts")} onRule={rule=>{setRuleTemplate('');setRuleSeed(null);setRuleOpen(rule);setArea('rules');}} onMaterial={(kind,message)=>{if(kind==='rule'){setRuleTemplate('');setRuleOpen('');setRuleSeed(message);setArea('rules');return;}setMaterial({kind,message});setArea(kind==="task"?"tasks":"calendar");}}/>)}
      {area==="calendar" && <CalendarView protonAccounts={accounts.filter(a=>a.preferences?.bridge).map(a=>a.id)} onAutomation={()=>{setRuleSeed(null);setRuleOpen("");setRuleTemplate("meeting_brief");setArea("rules");}} onOffline={()=>setOfflineTrigger(v=>v+1)} key={userId||"active-inbox"} userId={userId} onAccounts={()=>setArea("accounts")} onCompose={compose} onSettings={()=>setArea("preferences")} initial={calendarRef?{calendar:calendarRef,...(eventRef?{event:eventRef,occurrence:route?.occurrence}:{})}:undefined} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} source={material?.kind==="event"?material.message:undefined}/>}
      {area==="tasks" && <Suspense fallback={<p role="status">{tr("Aufgaben werden geladen …")}</p>}><InboxTasks initialId={taskRef} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} source={material?.kind==="task"?material.message:undefined}/></Suspense>}
      {area==="contacts" && <InboxContacts initialId={contactRef} refreshKey={contactRefresh} onSelect={id=>onNavigate?.(id?{id,kind:"inbox_contact"}:null)} assist={(prompt,resource)=>{setInboxPrompt({id:crypto.randomUUID(),prompt,resource});setChatOpen(true);setPane("Lumen");}} accounts={accounts} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext} compose={email=>compose({recipients:[email]})}/>}
      {area==="rules" && <Suspense fallback={<p role="status">{tr("Regeln werden geladen …")}</p>}><InboxRules initialTemplate={ruleTemplate} open={ruleOpen} key={ruleSeed?.reference_id||ruleTemplate||ruleOpen||'list'} initial={ruleSeed} accounts={accounts} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext}/></Suspense>}
      {area==="accounts" && <InboxAccounts contacts={contacts} login={login} onLoginOpened={()=>setLogin(null)} onOffline={()=>setOfflineTrigger(v=>v+1)} accounts={accounts} refresh={refresh} admin={admin} canCreate={canCreate} onDirty={setSectionDirty} onContext={setContext}/>}
      {area==="preferences" && <InboxPreferences accounts={accounts} onDirty={setSectionDirty} assist={prompt=>{setInboxPrompt({id:crypto.randomUUID(),prompt});setChatOpen(true);setPane("Lumen");}}/>}
      </fieldset>{ownChat&&(!drafting||composeDraft)&&<InboxChat key={drafting?composeDraft!.id:area+":"+(context?.area===area?context.resource||"":"")} draftPrompt={["contacts","preferences"].includes(area)?inboxPrompt:undefined} onPromptConsumed={()=>setInboxPrompt(null)} onComplete={drafting?()=>void composerController.current?.look():area==="contacts"?()=>setContactRefresh(v=>v+1):undefined} scope={drafting?{area:"drafts",resource:composeDraft!.id,title:composeDraft!.subject}:context?.area===area?context:{area}} canCreate={canCreate} visible={chatOpen} close={closeChat} onDirty={setChatDirty} beforeSend={drafting?()=>composerController.current!.flush():undefined} applyToMail={drafting&&composeDraft?.state==="pending"?body=>composerController.current?.apply(body):undefined}/>}</div>
    </section></div>
  </div>;
}
