import {useEffect,useRef,useState,type ReactNode} from 'react';
import {Square,X} from 'lucide-react';
import {api,needsAI,states,type Task} from './api';
import {tr,locale, order } from './i18n';
import {Answer,ConnectAI,ConversationHistory,Shortened,Unread,WakeStatus} from './conversations';
import {ToolActivity} from './tool-activity';
import {MemorySources} from './memory-sources';
import {TaskChanges} from './proposals';

export function CodeTaskDetails({task,changed,close,children,changes=true}:{task:Task;changed:(task:Task)=>void;close:()=>void;children?:ReactNode;
  /** false in an app window that may not read a run's changes. */
  changes?:boolean}) {
  const dialog=useRef<HTMLDialogElement>(null),pending=useRef(false),opener=useRef(document.activeElement);
  const [events,setEvents]=useState<{id:number;kind:string;created:string;payload:{state?:string}}[]>([]);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  useEffect(()=>{const current=dialog.current;current?.showModal();return()=>{current?.close();if(opener.current instanceof HTMLElement&&opener.current.isConnected)opener.current.focus();};},[]);
  useEffect(()=>{
    const controller=new AbortController();
    void api<typeof events>('/tasks/'+task.id+'/events',undefined,undefined,controller.signal)
      .then(rows=>{if(!controller.signal.aborted)setEvents(rows);})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[task.id,task.revision]);
  const active=!['completed','failed','cancelled','interrupted'].includes(task.state);
  return <dialog ref={dialog} className="lc-dialog lc-code-trash lc-task-review" aria-labelledby="code-task-title"
    onCancel={e=>{e.preventDefault();if(!pending.current)close();}}>
    <div className="section-title"><span className="eyebrow">{tr(states[task.state]||task.state)}</span>
      <button type="button" aria-label={tr('Details schließen')} disabled={busy} onClick={close}><X size={18}/></button></div>
    <h2 id="code-task-title">{task.title}</h2>
    {error&&<p role="alert" className="error">{error}</p>}
    {task.error&&<p role="alert" className="error">{tr(task.error)}</p>}
    {needsAI(task)&&<ConnectAI/>}
    {active&&task.can_write&&<button className="secondary" disabled={busy} onClick={async()=>{
      if(pending.current)return;pending.current=true;setBusy(true);setError('');
      try{changed(await api<Task>('/tasks/'+task.id+'/cancel',{}));}
      catch(e){setError((e as Error).message);}
      finally{pending.current=false;setBusy(false);}
    }}><Square size={16}/>{tr('Durchlauf stoppen')}</button>}
    <ToolActivity task={task}/><MemorySources task={task} navigation={false}/>
    <details className="task-input"><summary>{tr('Auftrag und verwendeter Kontext')}</summary>
      <ConversationHistory task={task}/>{task.woken?<WakeStatus created={task.created}/>:<p className="proposal-text">{order(task.prompt)}</p>}
      {task.attachments?.map((source,index)=><p key={index} className="muted">{source.title} · {tr('Version')} {source.revision}<Unread pages={source.evidence?.pages_unreadable}/></p>)}
    </details>
    {children}
    {task.result&&<section><h3>{tr(active?'Bisheriges Ergebnis':'Ergebnis')}</h3><Answer text={task.result}/><Shortened task={task}/></section>}
    {changes&&task.kind==='assistant'&&<TaskChanges taskId={task.id} writable={task.can_write===true} navigation={false}/>}
    <details><summary>{tr('Verlauf dieses Durchlaufs')}</summary><ol className="lc-task-events">
      {[...events].reverse().map(event=><li key={event.id}><time dateTime={event.created}>{new Date(event.created).toLocaleString(locale())}</time>
        <span>{tr(event.payload.state?states[event.payload.state]||event.payload.state:event.kind==='task.created'?'Auftrag angelegt':'Status aktualisiert')}</span></li>)}
    </ol></details>
  </dialog>;
}
