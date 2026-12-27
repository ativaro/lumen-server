import { useEffect, useRef, useState } from "react";
import { ArrowUp, FolderPlus, ListTree, NotebookPen, Square, Wrench, X } from "lucide-react";
import { api, mayRerun, type Task } from "./api";
import { tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ConversationHistory, ConversationMessages, ProviderNote, useRerun } from "./conversations";
import { ToolActivity } from "./tool-activity";
import { RunCards, useWoken } from "./run-cards";
import { isDesktopPresentation } from "./app-routes";
import type { InboxMessage } from "./inbox-mail";
import { signed, type ComposeIntent } from "./inbox-composer";
import "./conversations.css";

export type InboxScope = {area:string;resource?:string|null;calendar?:string|null;occurrence?:string|null;title?:string};
type Project = {id:string;title:string;revision:number};
type Tool = {id:string;title:string;description:string;revision:number};
type Saved = {url:string;message:string;task?:string;target?:"note"|"project";operation_id?:string;revision?:number;project_id?:string};
type Analysis = {id:string;purpose:string;state:string;result:string|null;engine_trace?:Task["engine_trace"]};
const terminal = (task:Task|null) => !task || ["completed","failed","cancelled","interrupted"].includes(task.state);

export function InboxChat({scope,canCreate,message,onDirty,visible,close,beforeSend,onCompose,applyToMail,draftPrompt,onComplete,onPromptConsumed}:{draftPrompt?:{id:string;prompt:string;resource?:string}|null;onComplete?:()=>void;onPromptConsumed?:()=>void;beforeSend?:()=>Promise<unknown>;onCompose?:(intent:ComposeIntent)=>void;applyToMail?:(body:string)=>void;scope:InboxScope;canCreate:boolean;message?:InboxMessage;onDirty:(dirty:boolean)=>void;visible:boolean;close:()=>void}) {
  const [task,setTask]=useState<Task|null>(null),[prompt,setPrompt]=useState(""),[busy,setBusy]=useState(false),[loading,setLoading]=useState(true),[error,setError]=useState("");
  const [panel,setPanel]=useState<"note"|"project"|"tool"|null>(null),[title,setTitle]=useState(""),[body,setBody]=useState("");
  const [projects,setProjects]=useState<Project[]>([]),[project,setProject]=useState(""),[tools,setTools]=useState<Tool[]>([]),[tool,setTool]=useState("");
  const [steps,setSteps]=useState(false),[saved,setSaved]=useState<Saved|null>(null);
  const pending=useRef(false),alive=useRef(true),intent=useRef<{signature:string;id:string}|null>(null),editIntent=useRef(crypto.randomUUID()),input=useRef<HTMLTextAreaElement>(null);
  const [analyses,setAnalyses]=useState<Analysis[]>([]);
  const active=!terminal(task),source={area:scope.area,resource:scope.resource||null,calendar:scope.calendar||null,...(scope.occurrence?{occurrence:scope.occurrence}:{})},key=JSON.stringify(source);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{
    const c=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;setAnalyses([]);
    if(!message)return;
    async function load(){try{const rows=await api<Analysis[]>("/inbox/messages/"+message!.reference_id+"/analyses",undefined,undefined,c.signal);if(!c.signal.aborted){setAnalyses(rows);if(rows.some(row=>["queued","running"].includes(row.state)))timer=setTimeout(()=>void load(),2000);}}catch{/* Older short analyses are independent of the current conversation. */}}
    void load();return()=>{c.abort();clearTimeout(timer);};
  },[message?.reference_id]);
  useEffect(()=>{onDirty(Boolean(prompt.trim())||panel!==null||busy);return()=>onDirty(false);},[prompt,panel,busy,onDirty]);
  useEffect(()=>{
    const c=new AbortController();setLoading(true);setTask(null);setError("");setPanel(null);setPrompt("");setSaved(null);
    const query=new URLSearchParams({area:source.area,...(source.resource?{resource:source.resource}:{}),...(source.calendar?{calendar:source.calendar}:{}),...(source.occurrence?{occurrence:source.occurrence}:{})});
    void api<Task|null>("/inbox/chat?"+query,undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setTask(v);})
      .catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setLoading(false);});return()=>c.abort();
  },[key]);
  useEffect(()=>{
    if(!task||!active)return;const c=new AbortController();let fetching=false;
    async function load(){if(fetching||document.hidden)return;fetching=true;try{const value=await api<Task>("/tasks/"+task!.id,undefined,undefined,c.signal);if(!c.signal.aborted)setTask(old=>old?.id===value.id&&old.revision<=value.revision?value:old);}catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{fetching=false;}}
    const timer=setInterval(()=>void load(),1500);void load();return()=>{c.abort();clearInterval(timer);};
  },[task?.id,active]);
  useWoken(task,value=>{setTask(value);setSaved(null);});
  const promptSeed=useRef(''),completion=useRef(''),notifyComplete=useRef(onComplete);notifyComplete.current=onComplete;
  // However a turn ended, it may have changed what stands beside the chat.
  useEffect(()=>{if(task&&terminal(task)&&completion.current!==task.id){completion.current=task.id;notifyComplete.current?.();}},[task?.id,task?.state]);
  // After a turn in which Lumen changed the draft itself its answer is about the change, not a text for the mail.
  const [takable,setTakable]=useState("");
  useEffect(()=>{
    if(!applyToMail||task?.state!=="completed")return;const c=new AbortController();
    void api<{name:string;state:string}[]>("/tasks/"+task.id+"/tools",undefined,undefined,c.signal)
      .then(rows=>{if(!c.signal.aborted&&!rows.some(row=>row.name==="lumen_inbox_draft_edit"&&row.state!=="failed"))setTakable(task.id);}).catch(()=>{});
    return()=>c.abort();
  },[task?.id,task?.state,!!applyToMail]);
  useEffect(()=>{if(draftPrompt&&promptSeed.current!==draftPrompt.id&&(draftPrompt.resource||null)===(scope.resource||null)){promptSeed.current=draftPrompt.id;setPrompt(draftPrompt.prompt);onPromptConsumed?.();input.current?.focus();}},[draftPrompt?.id,key]);
  async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError("");try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
  const rerun=useRerun();
  const again=canCreate&&task&&task.state!=="completed"&&mayRerun(task)?()=>action(async()=>{const value=await rerun(task);if(alive.current){setTask(value);setSaved(null);}}):undefined;
  async function send(text=prompt,selectedTool?:Tool){
    if(!text.trim()||active||!canCreate||loading)return;
    await beforeSend?.();
    const signature=JSON.stringify({key,parent:task?.id,prompt:text,tool:selectedTool?.id,revision:selectedTool?.revision});
    if(intent.current?.signature!==signature)intent.current={signature,id:crypto.randomUUID()};
    const value=await api<Task>("/inbox/chat",{...source,prompt:text.trim(),parent_id:task?.id||null,operation_id:intent.current.id,...(selectedTool?{tool_id:selectedTool.id,tool_revision:selectedTool.revision}:{})});
    if(alive.current){setTask(value);setPrompt("");setPanel(null);intent.current=null;setSaved(null);}
  }
  async function open(next:typeof panel){
    if(panel===next){setPanel(null);return;}
    editIntent.current=crypto.randomUUID();setSaved(null);setTitle(scope.title||tr("Lumen Inbox"));setBody(task?.result||"");
    if(next==="project"){const rows=await api<Project[]>("/inbox/projects");setProjects(rows);setProject(rows[0]?.id||"");}
    if(next==="tool"){const rows=await api<Tool[]>("/inbox/chat/tools");setTools(rows);setTool(rows[0]?.id||"");setBody("");}
    setPanel(next);
  }
  async function save(){
    if(!task||!panel)return;
    const target=panel as "note"|"project",operation_id=editIntent.current;
    const value=await api<Saved>("/inbox/chat/"+task.id+"/save",{target,operation_id,title,body,...(panel==="project"?{project_id:project,project_revision:projects.find(p=>p.id===project)?.revision}:{})});setSaved({...value,task:task.id,target,operation_id,message:tr(target==="note"?"In Notes gespeichert.":"Mit Projekt verknüpft.")});setPanel(null);
  }
  const disabled=busy||loading||!canCreate;
  return <aside id="inbox-lumen-chat" className="li-chat" hidden={!visible} aria-label={tr("Lumen zum geöffneten Inhalt")}>
    <header><h2><LumenHalo active={active}/>Lumen</h2><div className="li-chat-header-actions"><button aria-label={tr("Arbeitsschritte")} aria-expanded={steps} onClick={()=>setSteps(v=>!v)}><ListTree size={17}/></button><button aria-label={tr("Lumen ausblenden")} onClick={close}><X size={17}/></button></div></header>
    <p className="li-chat-context">{tr("Zu")} {scope.title||tr(({mail:"Post",drafts:"Nachricht schreiben",calendar:"Kalender",tasks:"Aufgaben",contacts:"Kontakte",rules:"Regeln",accounts:"Konten",preferences:"Einstellungen"} as Record<string,string>)[scope.area])}</p>
    <div className="li-chat-turns" aria-busy={loading}>
      {task?<><ConversationHistory task={task} dialog/><ConversationMessages task={task} again={again} cards={visible&&<div className="conversation-asks"><RunCards task={task} writable={canCreate&&!isDesktopPresentation()} navigation={false}/></div>}/></>:<p className="muted" role="status">{tr(loading?"Gespräch wird geladen …":"Frag Lumen oder sag, was es mit diesem Inhalt tun soll.")}</p>}
      {steps&&task&&<ToolActivity task={task} expanded/>}
      {!!analyses.length&&<details><summary>{tr("Frühere Kurzanalysen")}</summary>{analyses.map(row=><section className="li-analysis" key={row.id}><h3>{tr(row.purpose==="reply"?"Antwortvorschlag":row.purpose==="steps"?"Nächste Schritte":"Zusammenfassung")}</h3><p>{row.result||tr(["queued","running"].includes(row.state)?"Lumen bearbeitet die Mail …":"Diese Analyse konnte nicht abgeschlossen werden.")}</p>{row.engine_trace&&<ProviderNote task={row as unknown as Task}/>}</section>)}</details>}
    </div>
    <div className="li-chat-handoffs">
      <button disabled={disabled||task?.state!=="completed"} aria-expanded={panel==="note"} onClick={()=>void action(()=>open("note"))}><NotebookPen size={16}/>{tr("In Notes")}</button>
      <button disabled={disabled||task?.state!=="completed"} aria-expanded={panel==="project"} onClick={()=>void action(()=>open("project"))}><FolderPlus size={16}/>{tr("Projekt zuordnen")}</button>
      <button disabled={disabled||active} aria-expanded={panel==="tool"} onClick={()=>void action(()=>open("tool"))}><Wrench size={16}/>{tr("Werkzeug")}</button>
    </div>
    {panel&&<form className="li-chat-editor" onSubmit={e=>{e.preventDefault();void action(async()=>{
      if(panel==="tool"){const selected=tools.find(t=>t.id===tool);if(selected)await send(tr("Verwende Werkzeug")+" „"+selected.title+"“ "+tr("für diesen Inhalt.")+"\n"+body,selected);}
      else await save();
    });}}><fieldset disabled={busy}><div className="li-chat-editor-heading"><h3>{tr(panel==="note"?"In Notes speichern":panel==="project"?"Projekt zuordnen":"Werkzeug ausführen")}</h3><button type="button" disabled={busy} aria-label={tr("Schließen")} onClick={()=>setPanel(null)}><X size={16}/></button></div>
      {panel==="note"&&<><label>{tr("Titel")}<input required maxLength={200} value={title} onChange={e=>setTitle(e.target.value)}/></label><label>{tr("Notiz")}<textarea rows={5} value={body} maxLength={50000} onChange={e=>setBody(e.target.value)}/></label><small>{tr("Mit Verweis auf den ursprünglichen Inbox-Inhalt.")}</small></>}
      {panel==="project"&&<><label>{tr("Projekt")}<select required value={project} onChange={e=>setProject(e.target.value)}><option value="">{tr("Projekt auswählen")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label><small>{tr("Das Original bleibt in Inbox. Andere Projektmitglieder erhalten dadurch keinen Postfachzugriff.")}</small>{!projects.length&&<p>{tr("Kein bearbeitbares Projekt verfügbar.")}</p>}</>}
      {panel==="tool"&&<><label>{tr("Werkzeug")}<select required value={tool} onChange={e=>setTool(e.target.value)}><option value="">{tr("Werkzeug auswählen")}</option>{tools.map(t=><option key={t.id} value={t.id}>{t.title}</option>)}</select></label>{!tools.length&&<p>{tr("Noch kein Werkzeug gespeichert.")} <a href="?app=code">{tr("In Code & Automation erstellen")}</a></p>}<label>{tr("Auftrag (optional)")}<textarea rows={3} value={body} onChange={e=>setBody(e.target.value)}/></label><small>{tr("Lumen verwendet das Werkzeug mit diesem Kontext. Seine Freigaben bleiben wirksam.")}</small></>}
      <div className="inline-actions"><button className="primary" disabled={busy||(panel==="project"&&!project)||(panel==="tool"&&!tool)}>{tr(busy?"Wird übernommen …":panel==="note"?"In Notes speichern":panel==="project"?"Zuordnen":"Ausführen")}</button><button type="button" disabled={busy} onClick={()=>setPanel(null)}>{tr("Abbrechen")}</button></div>
    </fieldset></form>}
    {saved&&<div role="status" className="li-notice">{saved.message} <a href={saved.url}>{tr("Öffnen")}</a>{saved.target&&<button disabled={busy} onClick={()=>void action(async()=>{await api("/inbox/chat/"+saved.task+"/undo",{target:saved.target,operation_id:saved.operation_id,revision:saved.revision,project_id:saved.project_id||null});setSaved(null);})}>{tr("Zurücknehmen")}</button>}</div>}
    {!panel&&!active&&<div className="li-chat-suggestions">{(applyToMail?["Kürzer formulieren","Freundlicher formulieren"]:message?["Zusammenfassen","Was muss ich tun?","Antwort vorbereiten"]:["Überblick geben","Nächste Schritte"]).map(text=><button key={text} disabled={disabled} onClick={()=>void action(()=>send(tr(text)))}>{tr(text)}</button>)}
      {task?.state==="completed"&&task.result&&(applyToMail?takable===task.id&&<button disabled={disabled} onClick={()=>applyToMail(task.result!)}>{tr("In Nachricht übernehmen")}</button>:message&&onCompose&&<button disabled={disabled} onClick={()=>void action(async()=>{const values=await api<ComposeIntent>("/inbox/messages/"+message.reference_id+"/compose?mode=reply");onCompose({...values,mode:"reply",body:signed(task.result!,(values.body||"").trim()),body_html:null,token:crypto.randomUUID()});})}>{tr("Als Antwort bearbeiten")}</button>)}</div>}
    <form className="li-chat-composer" onSubmit={e=>{e.preventDefault();void action(()=>send());}}><label className="sr-only" htmlFor="inbox-chat-prompt">{tr("Nachricht an Lumen")}</label><textarea ref={input} id="inbox-chat-prompt" rows={3} value={prompt} disabled={busy||loading||!canCreate} placeholder={tr("Frag Lumen oder sag, was es tun soll …")} onChange={e=>setPrompt(e.target.value)} onKeyDown={e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void action(()=>send());}}}/><button className="primary" type={active?"button":"submit"} aria-label={tr(active?"Antwort stoppen":"An Lumen senden")} disabled={disabled||(!active&&!prompt.trim())} onClick={active?()=>void action(async()=>{setTask(await api<Task>("/tasks/"+task!.id+"/cancel",{}));}):undefined}>{active?<Square size={17}/>:<ArrowUp size={17}/>}</button></form>
    {error&&<p className="error" role="alert">{error}</p>}
  </aside>;
}
