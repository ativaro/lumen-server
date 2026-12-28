import { accountFetch } from "./account-request.ts";
import { InChat } from "./chat-links";
import { Suspense, useEffect, useRef, useState, type MutableRefObject } from "react";
import { ArrowLeft, Check, ChevronDown, Clock, Download, ExternalLink, Forward, Paperclip, Reply, Send, Trash2, X } from "lucide-react";
import { api, csrf } from "./api";
import { tr, locale } from "./i18n";
import {InboxMailBody} from "./inbox-mail-body";
import {PhotoThumbnailCache} from "./photo-thumbnail-cache";
import { InboxRecipient } from "./inbox-recipient";
import type { DriveMailFile } from "./inbox-file-picker";
import type {MailTextHandle} from "./mail-text";
import {saveOfflineDraft,offlineActive} from "./inbox-offline-store";
import type {InboxPreferencesValue} from "./inbox-preferences";
import type { InboxAccount } from "./inbox-accounts";
import { movedAway } from "./inbox-provider-settings";
import { later } from "./ui";
import { DECIDED } from "./task-steps";

const InboxFilePicker=later(()=>import("./inbox-file-picker").then(module=>({default:module.InboxFilePicker})));
const MailText=later(()=>import("./mail-text").then(module=>({default:module.MailText})));
export type ForwardedMail={account_id?:string;reference_id:string;subject:string;sender:string;to:string;sent:string;body:string;body_html:string;external_images:{src:string;alt:string}[];truncated:boolean};
export type MailDraft={from_address?:string;id:string;revision:number;account_id:string;recipients:string[];cc:string[];bcc:string[];
  subject:string;body:string;body_html?:string|null;recipient_text?:{to:string;cc:string;bcc:string}|null;
  forward?:boolean;forwarded?:ForwardedMail|null;source_id?:string|null;sender_name?:string;attachments?:{id:string;name:string;size:number;content_type?:string;inline?:boolean;source?:{id:string;revision:number;version:number}}[];
  state?:string;expires?:string;scheduled_at?:string|null;detail?:string;};
export type ComposeIntent=Partial<MailDraft>&{token:string;mode?:"reply"|"reply_all"|"forward";source_attachments?:{id:number;name:string;size:number}[]};
export type MailComposerHandle={flush:()=>Promise<MailDraft>;apply:(body:string)=>void;look:()=>Promise<void>};
/** The server's rule (`inbox_draft_write::signed`): the signature stands under the text, once. */
export function signed(text:string,signature:string){
  const lines=(value:string)=>"\n"+value.split("\n").map(line=>line.trim()).filter(Boolean).join("\n")+"\n";
  return !signature.trim()||lines(text).includes(lines(signature))?text:text.trimEnd()+"\n\n"+signature;
}
export const draftStatus:Record<string,string>={pending:"Entwurf",queued:"Wird gesendet …",scheduled:"Geplant",sending:"Wird gesendet …",accepted:"Vom Mailserver angenommen",uncertain:"Versand unklar – im Postfach prüfen",declined:"Im Papierkorb"};
// What the server says about a mail that is no longer just released: it came back, or it waits for its next try.
export const draftLabel=(state:string,detail?:string)=>detail&&state==="pending"?"Nicht gesendet":detail&&(state==="queued"||state==="scheduled")?"Noch nicht gesendet":draftStatus[state]||"";
function formOf(draft:Partial<MailDraft>,accounts:InboxAccount[]){
  // A resting Google account takes nothing new.
  const account=(draft.revision||!movedAway(accounts.find(a=>a.id===draft.account_id))?draft.account_id:"")||accounts.find(a=>!movedAway(a))?.id||draft.account_id||accounts[0]?.id||"";
  const bridge=accounts.find(a=>a.id===account)?.preferences?.bridge;
  const from_address=bridge ? draft.from_address??(draft.revision||(draft.source_id&&!draft.forward)?"":bridge.default):undefined;
  return {from_address,id:draft.id||crypto.randomUUID(),account_id:account,toText:draft.recipient_text?.to??(draft.recipients?.length?draft.recipients.join(", ")+", ":""),
    ccText:draft.recipient_text?.cc??(draft.cc?.length?draft.cc.join(", ")+", ":""),bccText:draft.recipient_text?.bcc??(draft.bcc?.length?draft.bcc.join(", ")+", ":""),
    subject:draft.subject||"",body:draft.body??accounts.find(a=>a.id===account)?.preferences.signature??"",body_html:draft.body_html||null,source_id:draft.source_id||null,forward:!!draft.forward};
}
type Form=ReturnType<typeof formOf>;
function payload(value:Form){return{id:value.id,from_address:value.from_address,account_id:value.account_id,recipients:[],cc:[],bcc:[],subject:value.subject,body:value.body,body_html:value.body_html,
  source_id:value.source_id,forward:value.forward,recipient_text:{to:value.toText,cc:value.ccText,bcc:value.bccText}};}
/** The fields a saved text came from, to see what she has typed since. */
function typed({recipient_text:text,recipients:_,cc:__,bcc:___,...rest}:ReturnType<typeof payload>):Form{return{...rest,toText:text.to,ccText:text.cc,bccText:text.bcc};}
// What changes together when somebody else writes on the draft.
const TOGETHER:(keyof Form)[][]=[["account_id","from_address"],["toText"],["ccText"],["bccText"],["subject"],["body","body_html"],["source_id","forward"]];
const THEIRS="Der Entwurf wurde geändert, bitte prüfen.",MINE="Der Entwurf wurde geändert, bitte prüfen. Was du gerade getippt hast, ist geblieben.";
/** A write that found a newer version: the window shows it now, and whatever was to follow waits for her. */
class Outdated extends Error{}
const late=(e:unknown)=>(e as {status?:number}).status===409;

export function MailComposer({userId,initial,accounts,canCreate,inline=false,onDirty,onSaved,onClose,controller}:{
  userId?:string;initial:ComposeIntent;accounts:InboxAccount[];canCreate:boolean;inline?:boolean;onDirty:(dirty:boolean)=>void;
  onSaved?:(draft:MailDraft)=>void;onClose:()=>void;controller?:MutableRefObject<MailComposerHandle|null>;
}){
  const [form,setForm]=useState(()=>formOf(initial,accounts)),[draft,setDraft]=useState<MailDraft|null>(()=>initial.revision?initial as MailDraft:null);
  const formRef=useRef(form);formRef.current=form;
  // Why the last try did not go out. The next save clears it on the server; she keeps reading it until she sends again.
  const [reason,setReason]=useState((initial.state||"pending")==="pending"&&initial.detail||"");
  const server=useRef(draft),first=useRef<ReturnType<typeof payload>|null>(null),savedHash=useRef(initial.revision?JSON.stringify(payload(form)):"");
  const retry=useRef<{value:ReturnType<typeof payload>;revision:number}|null>(null);
  const inFlight=useRef<Promise<MailDraft>|null>(null),alive=useRef(true),acting=useRef(false);
  const callbacks=useRef({onDirty,onSaved,onClose});callbacks.current={onDirty,onSaved,onClose};
  const [saving,setSaving]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(""),[ready,setReady]=useState(false);
  const [offlineError,setOfflineError]=useState(""),[changed,setChanged]=useState("");
  const [details,setDetails]=useState(!inline),[cc,setCc]=useState(!!form.ccText),[bcc,setBcc]=useState(!!form.bccText),[at,setAt]=useState("");
  const [queue,setQueue]=useState<{id:string;file:File;inline:boolean}[]>([]),[uploading,setUploading]=useState(false),[forwarded,setForwarded]=useState<Set<number>>(new Set());
  const [sourcePicker,setSourcePicker]=useState(false);
  const textEditor=useRef<MailTextHandle|null>(null);
  const driveImports=useRef(new Map<string,string>());
  const abort=useRef<AbortController|null>(null),imports=useRef(new Map<number,string>()),sendIntent=useRef<{revision:number;send_at:string|null}|null>(null);
  const state=draft?.state||"pending",editing=state==="pending",hash=JSON.stringify(payload(form));
  // A new mail into which nothing was entered yet: nothing is saved, and closing it leaves no empty draft behind.
  const signature=accounts.find(a=>a.id===form.account_id)?.preferences.signature??"";
  const untouched=!server.current&&!queue.length&&!form.source_id&&!form.forward&&form.body.trim()===signature.trim()&&![form.toText,form.ccText,form.bccText,form.subject].some(value=>value.trim());
  function update(change:Partial<Form>){const next={...formRef.current,...change};formRef.current=next;setForm(next);}
  // A version this window did not write is shown before anything else goes out: each field it changed takes the new
  // value, unless she typed into it since the last save.
  function accept(value:MailDraft,written=false){
    const before=server.current;
    if(!written&&before&&value.revision>before.revision){
      const theirs=formOf(value,accounts),was=formOf(before,accounts),sent=typed(JSON.parse(savedHash.current)),next={...formRef.current};
      let said="";
      for(const keys of TOGETHER){
        const equal=(a:Form,b:Form)=>keys.every(key=>a[key]===b[key]);
        if(equal(theirs,was))continue;
        const hers=!equal(next,sent),taken=Object.fromEntries(keys.map(key=>[key,theirs[key]]));
        Object.assign(sent,taken);if(!hers)Object.assign(next,taken);
        said=hers||said===MINE?MINE:THEIRS;
      }
      savedHash.current=JSON.stringify(payload(sent));update(next);
      if(said){setChanged(said);setDetails(true);}
    }
    if(value.state==="pending"&&value.detail)setReason(value.detail);server.current=value;if(alive.current){setDraft(value);callbacks.current.onSaved?.(value);}return value;
  }
  // Reads the version the server holds; says whether somebody else has written on the draft meanwhile.
  async function catchUp(){
    const before=server.current;if(!before)return false;
    const value=await api<MailDraft>("/inbox/drafts/"+before.id);
    if(!alive.current||server.current!==before)return false;
    const newer=value.revision>before.revision;
    if(newer){retry.current=sendIntent.current=null;if(value.state==="pending"){setChanged(old=>old||THEIRS);setDetails(true);}}
    accept(value);return newer;
  }
  // Lumen beside the window, or her yes on a card, may have written on the draft.
  async function look(){await inFlight.current?.catch(()=>{});if(!acting.current)await catchUp().catch(()=>{});}
  async function persist():Promise<MailDraft>{
    if(inFlight.current)return inFlight.current;
    const snapshot=payload(formRef.current),signature=JSON.stringify(snapshot);
    if(!retry.current&&server.current&&savedHash.current===signature&&(!server.current.expires||Date.parse(server.current.expires)>Date.now()+60000))return server.current;
    if(!server.current)first.current ||= snapshot;
    const submitted=retry.current?.value||(server.current?snapshot:first.current!);
    setSaving(true);
    const operation=(async()=>{
      const previous=server.current;
      if(previous)retry.current ||= {value:submitted,revision:previous.revision};
      const value=await api<MailDraft>("/inbox/drafts"+(previous?"/"+previous.id:""),{...submitted,revision:retry.current?.revision||previous?.revision||0},previous?"PUT":"POST")
        .catch(async e=>{if(previous&&late(e)&&await catchUp())throw new Outdated(tr(THEIRS));throw e;});
      savedHash.current=JSON.stringify(submitted);first.current=null;retry.current=null;accept(value,true);if(alive.current)setError("");return value;
    })();inFlight.current=operation;
    try{return await operation;}finally{inFlight.current=null;if(alive.current)setSaving(false);}
  }
  async function flush(){
    if(inFlight.current)await inFlight.current;
    let value=await persist();
    if(savedHash.current!==JSON.stringify(payload(formRef.current)))value=await persist();
    return value;
  }
  // A text taken over keeps the signature that stands in the draft.
  if(controller)controller.current={flush,look,apply:body=>{if(!editing||acting.current)return;const old=formRef.current.body;
    update({body:signed(old,signature)===old?signed(body,signature):body,body_html:null});}};
  useEffect(()=>{const again=()=>void look();window.addEventListener(DECIDED,again);return()=>window.removeEventListener(DECIDED,again);});
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;abort.current?.abort();if(controller)controller.current=null;callbacks.current.onDirty(false);};},[]);
  useEffect(()=>{callbacks.current.onDirty(editing&&!untouched&&(hash!==savedHash.current||saving||busy||!!queue.length));},[hash,saving,busy,draft?.revision,editing,queue.length]);
  useEffect(()=>{
    if(!canCreate||!editing||busy||untouched)return;
    const timer=setTimeout(()=>{void persist().catch(e=>{if(alive.current&&!(e instanceof Outdated))setError((e as Error).message);});},server.current?750:0);
    return()=>clearTimeout(timer);
  },[hash,canCreate,editing,busy,draft?.revision]);
  // A mail that waits for its next try says so, whichever way it was released: watch it until it went or came back.
  const moving=["queued","sending"].includes(state)||state==="scheduled"&&!!draft?.detail;
  useEffect(()=>{
    if(!draft||!moving)return;
    const c=new AbortController();let pending=false;
    const timer=setInterval(()=>{if(pending||document.hidden)return;pending=true;void api<MailDraft>("/inbox/drafts/"+draft.id,undefined,undefined,c.signal)
      .then(value=>{if(!c.signal.aborted&&!acting.current)accept(value);}).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{pending=false;});},1000);
    return()=>{c.abort();clearInterval(timer);};
  },[draft?.id,state,moving]);
  useEffect(()=>{
    if(!userId||!offlineActive(userId)||!editing||untouched)return;
    const snapshot={payload:payload(form),base:server.current?.revision||0,pending:hash!==savedHash.current,attachments:server.current?.attachments?.length||0,updated:Date.now()};
    const timer=setTimeout(()=>{void saveOfflineDraft(userId,snapshot).then(()=>{if(alive.current)setOfflineError("");}).catch(()=>{if(alive.current)setOfflineError(tr("Die lokale Offlinekopie konnte nicht gespeichert werden. Dein Serverentwurf bleibt erhalten."));});},250);
    return()=>clearTimeout(timer);
  },[hash,userId,draft?.revision,editing]);
  async function act(fn:()=>Promise<void>){if(acting.current)return false;acting.current=true;setBusy(true);setError("");try{await fn();return true;}catch(e){
    // A write on an older version: the window shows the newer one, and she decides again.
    const shown=e instanceof Outdated||late(e)&&await catchUp().catch(()=>false);
    if(alive.current&&!shown)setError((e as Error).message);return false;}finally{acting.current=false;if(alive.current)setBusy(false);}}
  async function send(sendAt:string|null){
    if(!senderReady)throw Error(tr("Bitte eine bestätigte Absenderadresse auswählen und erneut prüfen."));
    if(queue.length)throw Error(tr("Warte, bis alle Anhänge übertragen sind."));
    if(!formRef.current.toText.trim()||!formRef.current.subject.trim()||!formRef.current.body.trim())throw Error(tr("Empfänger, Betreff und Nachricht vor dem Senden ergänzen."));
    const value=await flush();
    setReason("");setChanged("");
    sendIntent.current ||= {revision:value.revision,send_at:sendAt};
    const request=sendIntent.current;
    try{accept(await api<MailDraft>("/inbox/drafts/"+value.id+"/approve",request));sendIntent.current=null;}
    catch(e){sendIntent.current=null;if(await catchUp()&&late(e))return;throw e;}
  }
  async function attach(items=queue){
    const c=new AbortController();abort.current=c;setUploading(true);
    try{let value=await flush();for(const item of items){
      const response=await accountFetch("/api/inbox/drafts/"+value.id+"/attachments/"+item.id+"?"+new URLSearchParams({revision:String(value.revision),name:item.file.name,size:String(item.file.size),inline:String(item.inline)}),{
        method:"POST",headers:{"Content-Type":"application/octet-stream",...(csrf?{"X-Lumen-CSRF":csrf}:{})},body:item.file,signal:c.signal});
      const data=await response.json();if(!response.ok)throw Object.assign(Error(tr(typeof data.detail==="string"?data.detail:"Anhang konnte nicht gespeichert werden.")),{status:response.status});value=accept(data);if(item.inline)textEditor.current?.image(item.id,item.file.name);setQueue(old=>old.filter(v=>v.id!==item.id));
    }}catch(e){if(c.signal.aborted)throw Error(tr("Upload unterbrochen. Bereits gespeicherte Anhänge bleiben erhalten."));throw e;}finally{abort.current=null;setUploading(false);}
  }
  function attachLocal(files:File[],inline=false){
    if(acting.current||!canCreate||!editing)return;
    if(inline&&files.some(file=>file.type.startsWith("image/")&&file.size>10*1024**2)){setError(tr("Bilder im Text dürfen höchstens 10 MiB groß sein."));return;}
    if(files.length+(server.current?.attachments?.length||0)>1000){setError(tr("Für mehr als 1000 Anhänge mehrere Nachrichten verwenden."));return;}
    const items=files.map(file=>({id:crypto.randomUUID(),file,inline:inline&&/^image\/(png|jpeg|gif|webp)$/.test(file.type)}));setQueue(items);void act(()=>attach(items));
  }
  async function attachDrive(files:DriveMailFile[]){return act(async()=>{
    let value=await flush();if(files.length+(value.attachments?.length||0)>1000)throw Error(tr("Für mehr als 1000 Anhänge mehrere Nachrichten verwenden."));
    for(const file of files){const key=file.id+":"+file.revision;let operation=driveImports.current.get(key);if(!operation){operation=crypto.randomUUID();driveImports.current.set(key,operation);}
      value=accept(await api<MailDraft>("/inbox/drafts/"+value.id+"/drive-attachments/"+file.id,{revision:value.revision,file_revision:file.revision,operation_id:operation}));
    }
  });}
  async function linkDrive(files:DriveMailFile[]){return act(async()=>{for(const file of files){const value=await api<{url:string;name:string}>('/inbox/drive/'+file.id+'/link?revision='+file.revision);textEditor.current?.link(value.url,value.name);}await flush();});}
  const original=form.forward?(draft?.forwarded||initial.forwarded):null;
  const [forwardImages,setForwardImages]=useState(false),[forwardCache]=useState(()=>new PhotoThumbnailCache());
  useEffect(()=>{const c=new AbortController();if(original?.external_images.length)void api<InboxPreferencesValue>('/inbox/preferences',undefined,undefined,c.signal).then(v=>setForwardImages(v.load_images)).catch(()=>{});return()=>c.abort();},[original?.reference_id]);
  useEffect(()=>()=>forwardCache.clear(),[forwardCache]);
  const blocked=busy||!canCreate,title=inline?tr((form.forward?'forward':initial.mode)==="forward"?"Weiterleiten":"Antworten"):tr("Neue Nachricht");
  const sender=accounts.find(a=>a.id===form.account_id);
  // Gmail forwards a mail of its own mailbox as a whole: with its attachments, under a subject it builds itself.
  const gmailOriginal=!!original&&!!accounts.find(a=>a.id===original.account_id)?.service_id,gmailForward=gmailOriginal&&original!.account_id===form.account_id;
  const bridge=sender?.preferences?.bridge;
  const senderReady=!bridge||bridge.senders.includes(form.from_address||"");
  const saved=!!draft&&savedHash.current===hash&&!saving;
  const saveStatus=<span className="li-compose-saved" role="status">{saved&&<Check size={14}/>} {!untouched&&tr(saving?"Speichert …":saved?"Entwurf gespeichert":"Noch nicht gespeichert")}</span>;
  const closeButton=<button type="button" disabled={blocked||!!queue.length} aria-label={tr("Schließen und als Entwurf behalten")} onClick={()=>void act(async()=>{if(!untouched)await flush();callbacks.current.onClose();})}><X size={17}/></button>;
  const sendControls=<div className="li-compose-send"><button type="button" className="primary" disabled={blocked||!senderReady||!ready||!form.toText.trim()||!form.subject.trim()||(!form.body.trim()&&!original)||!!queue.length} onClick={()=>void act(()=>send(null))}><Send size={17}/>{tr("Senden")}</button><details onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false;}} onKeyDown={e=>{if(e.key==="Escape"){e.preventDefault();e.currentTarget.open=false;e.currentTarget.querySelector("summary")?.focus();}}}><summary aria-label={tr("Später senden")}><ChevronDown size={17}/></summary><div className="li-compose-menu"><strong>{tr("Später senden")}</strong><button type="button" disabled={blocked} onClick={()=>void act(async()=>{const date=new Date();date.setDate(date.getDate()+1);date.setHours(9,0,0,0);await send(date.toISOString());})}>{tr("Morgen, 09:00")}</button><label>{tr("Zeitpunkt wählen")}<input type="datetime-local" value={at} onChange={e=>setAt(e.target.value)}/></label><button type="button" disabled={blocked||!at} onClick={()=>void act(()=>send(new Date(at).toISOString()))}>{tr("Für diesen Zeitpunkt planen")}</button></div></details></div>;
  return <section className={"li-compose"+(inline?" li-compose-inline":" li-compose-focus")+(original?" li-compose-forward":"")} aria-label={tr("Nachricht schreiben")} aria-disabled={!canCreate} onDragOver={e=>{if(e.dataTransfer.types.includes("Files"))e.preventDefault();}} onDrop={e=>{const files=Array.from(e.dataTransfer.files);if(files.length){e.preventDefault();attachLocal(files);}}}>
    {!inline&&<header className="li-pagehead"><div><h2>{title}</h2>{editing&&saveStatus}</div>{editing&&<div className="li-compose-top-actions">{sendControls}{closeButton}</div>}</header>}
    {draft && state !== "declined" && <InChat key={draft.id} closed share={false} kind="mail_draft" id={draft.id} title={draft.subject}/>}
    {sourcePicker&&<Suspense fallback={<p role="status">{tr("Dateiauswahl wird geöffnet …")}</p>}><InboxFilePicker busy={busy} error={error} onLocal={attachLocal} onDrive={attachDrive} onLink={linkDrive} close={()=>setSourcePicker(false)}/></Suspense>}
    {error&&!sourcePicker&&canCreate&&<div className="li-compose-error" role="alert"><p>{tr(error)}</p>{editing&&<button disabled={busy} onClick={()=>void act(async()=>{await flush();})}>{tr("Erneut speichern")}</button>}</div>}
    {offlineError&&<p role="status" className="li-notice">{offlineError}</p>}
    {editing?<>{inline&&<header className="li-compose-head"><div>{initial.mode==="forward"?<Forward size={17}/>:<Reply size={17}/>}<span>{title}</span><button type="button" disabled={blocked} aria-label={tr("Absender und Betreff bearbeiten")} aria-expanded={details} onClick={()=>setDetails(v=>!v)}><ChevronDown size={16}/></button></div>{saveStatus}{closeButton}</header>}
      {changed&&<div className="li-compose-error" role="alert"><p>{tr(changed)}</p></div>}
      {reason&&<div className="li-compose-error" role="alert"><p><strong>{tr("Nicht gesendet")}</strong></p><p>{tr(reason)}</p></div>}
      <fieldset disabled={blocked}><div className="li-compose-fields">
        {details&&(accounts.length>1?<label><span>{tr("Von")}</span><select value={form.account_id} onChange={e=>update({account_id:e.target.value,from_address:accounts.find(a=>a.id===e.target.value)?.preferences?.bridge?.default})}>{accounts.filter(a=>a.id===form.account_id||!movedAway(a)).map(a=><option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>:bridge?null:<p className="li-compose-from">{tr("Von")} <span>{sender?.address}</span></p>)}
        {bridge&&<label><span>{tr("Absender")}</span><select required value={senderReady?form.from_address:""} onChange={e=>update({from_address:e.target.value})}>
          <option value="" disabled>{tr("Absender auswählen")}</option>{bridge.senders.map(address=><option key={address}>{address}</option>)}</select></label>}
        <div className="li-compose-to"><div className="li-compose-address"><span>{tr("An")}</span><InboxRecipient label={tr("Empfänger")} value={form.toText} disabled={blocked} change={toText=>update({toText})}/></div><button type="button" aria-expanded={cc} onClick={()=>setCc(v=>!v)}>Cc</button><button type="button" aria-expanded={bcc} onClick={()=>setBcc(v=>!v)}>Bcc</button></div>
        {(cc||!!form.ccText)&&<div className="li-compose-address"><span>Cc</span><InboxRecipient label="Cc" value={form.ccText} disabled={blocked} change={ccText=>update({ccText})}/></div>}
        {(bcc||!!form.bccText)&&<div className="li-compose-address"><span>Bcc</span><InboxRecipient label="Bcc" value={form.bccText} disabled={blocked} change={bccText=>update({bccText})}/></div>}
        {details&&<label className="li-compose-subject"><span>{tr("Betreff")}</span><input aria-label={tr("Betreff")} placeholder={tr("Betreff")} maxLength={200} value={form.subject} readOnly={gmailForward} onChange={e=>update({subject:e.target.value})}/></label>}
      </div>
      <Suspense fallback={<p role="status">{tr("Nachricht wird geladen …")}</p>}><MailText draft={form.id} handle={textEditor} onFiles={attachLocal} signature={sender?.preferences.signature} html={form.body_html} text={form.body} readOnly={blocked} onReady={()=>setReady(true)} onChange={update}>
        <button type="button" disabled={blocked||!!queue.length} onClick={()=>{setError("");setSourcePicker(true);}}><Paperclip size={17}/>{tr("Anhängen")}</button>
      </MailText></Suspense>
      {original&&<section className="li-forwarded" aria-label={tr('Weitergeleitete Originalnachricht')}><header><div><strong><Forward size={16}/>{tr('Weitergeleitete Nachricht')}</strong><p>{original.sender} · {original.subject}</p></div><button type="button" aria-label={tr('Original entfernen')} title={tr('Original entfernen')} disabled={blocked} onClick={()=>update({forward:false})}><X size={17}/></button></header>
        {!!original.external_images.length&&!forwardImages&&<button type="button" onClick={()=>setForwardImages(true)}>{tr('Bilder im Original anzeigen')}</button>}
        <div className="li-forwarded-content"><InboxMailBody html={original.body_html} text={original.body} images={original.external_images} message={original.reference_id} showImages={forwardImages} cache={forwardCache}/></div>
        {gmailOriginal&&<p className="muted">{tr(gmailForward?'Gmail leitet die ganze Originalmail mit allen Anhängen weiter und setzt den Betreff selbst.':'Aus einem anderen Postfach gehen die Anhänge dieser Gmail-Mail nicht mit.')}</p>}
        {original.truncated&&!gmailForward&&<p className="muted">{tr('Das Original wurde vom Mailanbieter nur gekürzt geliefert.')}</p>}
      </section>}
      {!!initial.source_attachments?.length&&<details className="li-compose-source-files"><summary>{tr("Anhänge der Originalmail")}</summary>{initial.source_attachments.map(file=><button type="button" key={file.id} disabled={busy||forwarded.has(file.id)} onClick={()=>void act(async()=>{const value=await flush();let operation=imports.current.get(file.id);if(!operation){operation=crypto.randomUUID();imports.current.set(file.id,operation);}accept(await api<MailDraft>("/inbox/drafts/"+value.id+"/source-attachments/"+file.id,{revision:value.revision,source_id:value.source_id,operation_id:operation}));setForwarded(old=>new Set([...old,file.id]));})}>{file.name} · {tr(forwarded.has(file.id)?"Übernommen":"Anhang übernehmen")}</button>)}</details>}
      {!!draft?.attachments?.length&&<div className="li-compose-files">{draft.attachments.map(file=><span key={file.id}>{file.content_type&&<details className="li-attachment-preview"><summary>{tr("Bildvorschau")}</summary><img src={"/api/inbox/drafts/"+draft.id+"/attachments/"+file.id+"?preview=true"} alt={file.name} loading="lazy"/></details>}<a href={"/api/inbox/drafts/"+draft.id+"/attachments/"+file.id} download><Download size={14}/>{file.name}</a><small>{new Intl.NumberFormat(locale(), {style:"unit", unit:"byte"}).format(file.size)}</small>{file.source&&<a href={"?app=files&file="+file.source.id} target="_blank" rel="noreferrer" aria-label={tr("Original in Drive")+": "+file.name} title={tr("Original in Drive")}><ExternalLink size={14}/></a>}<button type="button" aria-label={tr("Anhang entfernen")+": "+file.name} disabled={busy} onClick={()=>void act(async()=>{textEditor.current?.removeImage(file.id);const value=await flush();accept(await api<MailDraft>("/inbox/drafts/"+value.id+"/attachments/"+file.id+"?revision="+value.revision,undefined,"DELETE"));})}><X size={14}/></button></span>)}</div>}
      {!!queue.length&&<p className="li-notice">{tr(uploading?"Anhänge werden hochgeladen …":"Anhänge noch nicht übertragen")}{!uploading&&<button type="button" disabled={busy} onClick={()=>void act(()=>attach())}>{tr("Übertragung erneut versuchen")}</button>}</p>}
      </fieldset>
      <footer className="li-compose-footer">{inline&&sendControls}<span>{tr("Nicht gesendet? Bleibt als Entwurf.")}</span>{uploading?<button type="button" onClick={()=>abort.current?.abort()}>{tr("Hochladen abbrechen")}</button>:<button type="button" disabled={blocked} aria-label={tr("Entwurf in den Papierkorb")} onClick={()=>void act(async()=>{if(untouched){callbacks.current.onClose();return;}const value=await flush();accept(await api<MailDraft>("/inbox/drafts/"+value.id+"/decline",{revision:value.revision}));})}><Trash2 size={17}/></button>}</footer>
    </>:<div className="li-compose-result" role="status"><h3>{tr(draftLabel(state,draft?.detail)||state)}</h3><p>{[draft?.recipients.join(", "),draft?.cc?.length&&"Cc: "+draft.cc.join(", "),draft?.bcc?.length&&"Bcc: "+draft.bcc.join(", "),draft?.subject].filter(Boolean).join(" · ")}</p>{draft?.detail&&<p>{tr(draft.detail)}</p>}
      {state==="scheduled"&&draft?.scheduled_at&&<p><Clock size={16}/> {new Date(draft.scheduled_at).toLocaleString(locale())}</p>}
      {["queued","scheduled","declined"].includes(state)&&<button disabled={busy||!canCreate} onClick={()=>void act(async()=>{const value=await api<MailDraft>("/inbox/drafts/"+draft!.id+(state==="declined"?"/restore":"/cancel"),{revision:draft!.revision});sendIntent.current=null;accept(value);})}>{tr(state==="declined"?"Wiederherstellen":state==="queued"?"Zurücknehmen":"Zurück zum Entwurf")}</button>}
      <button disabled={busy} onClick={()=>callbacks.current.onClose()}><ArrowLeft size={16}/>{tr(inline?"Zur Nachricht":"Zur Post")}</button>
    </div>}
  </section>;
}
