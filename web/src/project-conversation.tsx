import {useEffect,useRef,useState,type MouseEvent} from 'react';
import {ArrowLeft,ArrowUp,Square,FileText,ListChecks,X} from 'lucide-react';
import {api,type Task} from './api';
import {tr} from './i18n';
import type {Project} from './project-collections';
import {ConversationPage} from './conversation-page';
import {ProjectOutput} from './project-output';
import {Dictation} from './dictation';
import {isDesktopPresentation,isMobilePresentation} from './app-routes';

/** Dictation into a project question. The server takes it from a signed-in browser only, not from a device or app session. */
export function ProjectDictation({disabled,field,onText,onBusy}:{disabled:boolean;field:string;onText:(text:string)=>void;onBusy:(busy:boolean)=>void}) {
  if(isDesktopPresentation()||isMobilePresentation())return null;
  return <Dictation textOnly attachments={[]} disabled={disabled} onBusy={onBusy} onText={text=>{onText(text);requestAnimationFrame(()=>document.getElementById(field)?.focus());}}/>;
}

export function ProjectConversation({task,changed,close,dirty,project,createdTask,regenerate,research,previewSource}:{task:Task;changed:(task:Task)=>void;close:()=>void;dirty:(value:boolean)=>void;project:Project;createdTask:(id:string)=>void;regenerate:()=>void;research:(topic:string)=>void;previewSource:(source:{id:string;kind:'file'|'note'|'conversation';revision:number})=>void}) {
  const [prompt,setPrompt]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState(''),[voiceBusy,setVoiceBusy]=useState(false);
  const [status,setStatus]=useState<{changed:number;unavailable:number;added:number;outdated:boolean;forTask?:string;sources?:{id:string;kind:'file'|'note'|'conversation';revision:number}[]}|null>(null),[statusError,setStatusError]=useState(''),[statusRetry,setStatusRetry]=useState(0);
  const [savedNote,setSavedNote]=useState(false),[saving,setSaving]=useState(false),[taskEditor,setTaskEditor]=useState(false),[taskTitle,setTaskTitle]=useState('');
  const resultIntent=useRef({task:task.id,note:crypto.randomUUID(),item:crypto.randomUUID()}),taskDialog=useRef<HTMLDialogElement>(null),resultPending=useRef(false);
  const pending=useRef(false),submission=useRef<{parent:string;prompt:string;id:string}|null>(null);
  const active=!['completed','failed','cancelled','interrupted'].includes(task.state);
  useEffect(()=>{dirty(Boolean(prompt.trim()||taskEditor));return()=>dirty(false);},[prompt,taskEditor,dirty]);
  useEffect(()=>{if(resultIntent.current.task!==task.id){resultIntent.current={task:task.id,note:crypto.randomUUID(),item:crypto.randomUUID()};setSavedNote(false);setTaskEditor(false);}},[task.id]);
  useEffect(()=>{if(taskEditor)taskDialog.current?.showModal();else taskDialog.current?.close();},[taskEditor]);
  useEffect(()=>{
    if(active){setStatus(null);return;}const c=new AbortController();let fetching=false;
    const load=async()=>{if(document.hidden||fetching)return;fetching=true;try{const value=await api<NonNullable<typeof status>>(`/project-collections/${project.id}/conversations/${task.id}/source-status`,undefined,undefined,c.signal);if(!c.signal.aborted){setStatus({...value,forTask:task.id});setStatusError('');}}catch(e){if(!c.signal.aborted){setStatus(null);setStatusError((e as Error).message);}}finally{fetching=false;}};
    void load();window.addEventListener('focus',load);window.addEventListener('lumen-project-files',load);
    return()=>{c.abort();window.removeEventListener('focus',load);window.removeEventListener('lumen-project-files',load);};
  },[task.id,active,project.id,project.revision,statusRetry]);
  useEffect(()=>{
    if(!active)return;
    const controller=new AbortController();let fetching=false;
    async function load(){
      if(fetching)return;fetching=true;
      try{const current=await api<Task>('/tasks/'+task.id,undefined,undefined,controller.signal);if(!controller.signal.aborted&&current.revision>=task.revision)changed(current);}
      catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
      finally{fetching=false;}
    }
    void load();const timer=window.setInterval(load,1500);
    return()=>{controller.abort();clearInterval(timer);};
  },[task.id,active,changed]);
  async function send(say?:(text:string)=>Promise<boolean>){
    if(pending.current||active&&!say||!prompt.trim())return;
    const text=prompt.trim();
    if(active&&say){pending.current=true;try{if(await say(text))setPrompt(current=>current.trim()===text?'':current);}finally{pending.current=false;}return;}
    let request=submission.current;
    if(!request||request.parent!==task.id||request.prompt!==text)submission.current=request={parent:task.id,prompt:text,id:crypto.randomUUID()};
    pending.current=true;setBusy(true);setError('');
    try{const next=await api<Task>('/tasks',{prompt:text,parent_id:task.id,idempotency_key:request.id});changed(next);setPrompt('');submission.current=null;}
    catch(e){setError((e as Error).message);}
    finally{pending.current=false;setBusy(false);}
  }
  async function saveResult(toTask=false){
    if(resultPending.current||active||!task.result)return;
    resultPending.current=true;setSaving(true);setError('');
    const source=`${location.origin}/?app=conversations&task=${task.id}`;
    try{
      if(toTask){
        const row=await api<{id:string}>(`/project-collections/${project.id}/tasks`,{id:resultIntent.current.item,title:taskTitle.trim(),notes:`${task.title}\n\nQuelle: ${source}\nProjekt: ${project.title}`});
        setTaskEditor(false);createdTask(row.id);
      }else{
        await api('/documents',{operation_id:resultIntent.current.note,kind:'note',title:task.title,body:`${task.result}\n\nQuelle: [${project.title}](${source}) · Gespräch ${task.conversation_id||task.id}`,ai_allowed:false});
        setSavedNote(true);
      }
    }catch(e){setError((e as Error).message);}finally{resultPending.current=false;setSaving(false);}
  }
  function citation(event:MouseEvent<HTMLElement>){
    if(event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    const link=(event.target as HTMLElement).closest('a[href]');if(!link)return;
    const url=new URL(link.getAttribute('href')!,location.href);if(url.origin!==location.origin)return;
    const app=url.searchParams.get('app'),kind=app==='note'?'note':app==='files'?'file':app==='conversations'?'conversation':null;
    const id=url.searchParams.get('document')||url.searchParams.get('file')||url.searchParams.get('task');
    const source=(status?.forTask===task.id?status.sources:[])?.find(s=>s.kind===kind&&s.id===id);
    if(source){event.preventDefault();previewSource(source);}
  }
  return <section className="lpj-chat" aria-label={tr('Projektgespräch')} onClick={citation}>
    <button className="lpc-back" disabled={busy} onClick={()=>{if(!prompt.trim()||confirm(tr('Ungespeicherte Änderungen verwerfen?')))close();}}><ArrowLeft size={17}/>{tr(task.project_context?.format?'Alle Ausarbeitungen':'Gesprächsübersicht')}</button>
    {!task.project_context?.format&&<p className="muted">{tr(task.project_context?.purpose==='analysis'?'Analyse':task.project_context?.purpose==='research'?'Recherche':'Projektgespräch')}: {task.project_context?.title}</p>}
    {status?.forTask===task.id&&(status.outdated||status.added>0)&&<aside className="lpn-source-notice" role="status"><strong>{tr(status.outdated?'Quellenstand geändert':'Neue Quellen verfügbar')}</strong><p>{status.changed>0&&`${status.changed} ${tr('Quellen geändert')}. `}{status.unavailable>0&&`${status.unavailable} ${tr('Quellen nicht mehr verfügbar')}. `}{status.added>0&&`${status.added} ${tr('Quellen hinzugekommen')}. `}{tr('Diese Antwort bleibt auf ihrem bisherigen Quellenstand.')}</p><button disabled={active||saving} onClick={()=>{if(!prompt.trim()||confirm(tr('Ungespeicherte Änderungen verwerfen?')))regenerate();}}>{tr('Mit aktueller Auswahl neu erstellen')}</button></aside>}
    {statusError&&<p className="muted" role="status">{tr('Quellenstand konnte nicht geprüft werden.')} {statusError}<button onClick={()=>setStatusRetry(n=>n+1)}>{tr('Erneut prüfen')}</button></p>}
    {!active&&task.result&&<div className="lpn-result-actions"><span className="muted">{tr(project.role!=='reader'&&!project.archived?'Im Projekt gespeichert':'Privates Gespräch')}</span><button disabled={saving||savedNote} onClick={()=>void saveResult()}><FileText size={16}/>{tr(savedNote?'In Notes gespeichert':'In Notes speichern')}</button>{project.role!=='reader'&&!project.archived&&<button disabled={saving} onClick={()=>{setTaskTitle('');setTaskEditor(true);}}><ListChecks size={16}/>{tr('Aufgabe erstellen')}</button>}</div>}
    <ConversationPage selected={task} resultView={task.state==='completed'&&!!task.project_context?.format} result={task.state==='completed'&&task.project_context?.format?<ProjectOutput key={task.id} project={project.id} turn={task.id} previewSource={previewSource} actions={{
      followup:text=>{setPrompt(text);document.getElementById('project-followup')?.focus();},
      research,regenerate,openTask:createdTask,editable:project.role!=='reader'&&!project.archived&&task.can_write===true
    }}/>:undefined} draft={prompt} fileAnswer={(next,sent)=>{changed(next);setPrompt(current=>current.trim()===sent?'':current);}} select={next=>{if(next)changed(next);}} diagnose={()=>{}} writable={task.can_write===true} canCreate={false} refresh={async()=>{}} savedTool={()=>{}} projectOnly>
      {({stopping,stop,say}) =>
      <form className="lpj-composer" onSubmit={e=>{e.preventDefault();void send(say);}}>
        <label className="sr-only" htmlFor="project-followup">{tr('Frage zum Projekt')}</label>
        <textarea id="project-followup" value={prompt} rows={3} maxLength={12000} disabled={busy||voiceBusy} onChange={e=>setPrompt(e.target.value)}
          placeholder={tr(active&&say?'Lumen noch etwas sagen …':'Was möchtest du über dein Projekt wissen?')} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void send(say);}}}/>
        <div className="lpj-composer-actions">
          <ProjectDictation disabled={busy||active} field="project-followup" onBusy={setVoiceBusy} onText={text=>setPrompt(old=>(old?old+'\n':'')+text)}/>
          {active&&<button type="button" disabled={stopping} onClick={()=>void stop()}><Square size={16}/>{tr(task.state==='waiting_approval'?'Auftrag abbrechen':'Antwort stoppen')}</button>}
          {(!active||say)&&<button type="submit" disabled={busy||voiceBusy||!prompt.trim()}><ArrowUp size={16}/>{tr(busy?'Frage wird gesendet …':active?'Nachricht senden':'Frage senden')}</button>}
        </div>
      </form>
      }
    </ConversationPage>
    {error&&<p role="alert" className="error">{error}</p>}
    <dialog ref={taskDialog} className="lp-editor" aria-label={tr('Aufgabe aus Ergebnis')} onCancel={e=>{if(saving)e.preventDefault();else setTaskEditor(false);}}><form onSubmit={e=>{e.preventDefault();void saveResult(true);}}><header><h2>{tr('Was möchtest du als Nächstes tun?')}</h2><button type="button" aria-label={tr('Schließen')} disabled={saving} onClick={()=>setTaskEditor(false)}><X size={18}/></button></header><label>{tr('Aufgabe')}<input autoFocus required maxLength={160} value={taskTitle} disabled={saving} onChange={e=>setTaskTitle(e.target.value)}/></label><p className="muted">{tr('Die Aufgabe verweist auf dieses Ergebnis. Erinnerung oder Code-Aktion kannst du anschließend ergänzen.')}</p><button className="primary" disabled={saving||!taskTitle.trim()}>{tr('Aufgabe erstellen')}</button>{error&&<p role="alert" className="error">{error}</p>}</form></dialog>
  </section>;
}
