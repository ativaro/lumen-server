import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,ArrowUp,Square} from 'lucide-react';
import {api,type Task} from './api';
import {tr} from './i18n';
import {ConversationPage} from './conversation-page';

export function ProjectConversation({task,changed,close,dirty}:{task:Task;changed:(task:Task)=>void;close:()=>void;dirty:(value:boolean)=>void}) {
  const [prompt,setPrompt]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const pending=useRef(false),submission=useRef<{parent:string;prompt:string;id:string}|null>(null);
  const active=!['completed','failed','cancelled','interrupted'].includes(task.state);
  useEffect(()=>{dirty(Boolean(prompt.trim()));return()=>dirty(false);},[prompt,dirty]);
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
  },[task.id,task.revision,active,changed]);
  async function send(){
    if(pending.current||active||!prompt.trim())return;
    const text=prompt.trim();let request=submission.current;
    if(!request||request.parent!==task.id||request.prompt!==text)submission.current=request={parent:task.id,prompt:text,id:crypto.randomUUID()};
    pending.current=true;setBusy(true);setError('');
    try{const next=await api<Task>('/tasks',{prompt:text,parent_id:task.id,idempotency_key:request.id});changed(next);setPrompt('');submission.current=null;}
    catch(e){setError((e as Error).message);}
    finally{pending.current=false;setBusy(false);}
  }
  return <section className="lpj-chat" aria-label={tr('Projektgespräch')}>
    <button className="lpc-back" disabled={busy} onClick={()=>{if(!prompt.trim()||confirm(tr('Ungespeicherte Änderungen verwerfen?')))close();}}><ArrowLeft size={17}/>{tr('Zurück zum Projektjournal')}</button>
    <p className="muted">{tr(task.project_context?.purpose==='analysis'?'Analyse':task.project_context?.purpose==='research'?'Recherche':'Projektgespräch')}: {task.project_context?.title}</p>
    <ConversationPage selected={task} draft={prompt} fileAnswer={(next,sent)=>{changed(next);setPrompt(current=>current.trim()===sent?'':current);}} select={next=>{if(next)changed(next);}} diagnose={()=>{}} writable={task.can_write===true} canCreate={false} refresh={async()=>{}} savedTool={()=>{}} projectOnly>
      {({stopping,stop}) =>
      <form className="lpj-composer" onSubmit={e=>{e.preventDefault();void send();}}>
        <label className="sr-only" htmlFor="project-followup">{tr('Frage zum Projekt')}</label>
        <textarea id="project-followup" value={prompt} rows={3} maxLength={12000} disabled={busy} onChange={e=>setPrompt(e.target.value)}
          placeholder={tr('Was möchtest du über dein Projekt wissen?')} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void send();}}}/>
        <button type={active?'button':'submit'} disabled={active?stopping:busy||!prompt.trim()} onClick={active?()=>void stop():undefined}>{active?<Square size={16}/>:<ArrowUp size={16}/ >}{tr(active?'Antwort stoppen':busy?'Frage wird gesendet …':'Frage senden')}</button>
      </form>
      }
    </ConversationPage>
    {error&&<p role="alert" className="error">{error}</p>}
  </section>;
}
