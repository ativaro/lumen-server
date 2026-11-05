import {useEffect,useRef,useState} from 'react';
import {Files} from 'lucide-react';
import {api,type Task} from './api';
import {tr} from './i18n';

type FileUpdate={id:string;revision:number;title:string;deferred:boolean};
type Updates={files:FileUpdate[]};

export function ProjectFileUpdates({task,select,embedded,draft}:{task:Task;select:(next:Task,sent:string)=>void;embedded:boolean;draft:string}){
  const path='/project-collections/'+task.project_context!.id+'/conversations/'+task.id+'/file-updates';
  const [files,setFiles]=useState<FileUpdate[]>([]),[open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const revision=useRef(0), request=useRef<{batch:string;id:string}|null>(null), alive=useRef(true), writing=useRef(false);
  useEffect(()=>{
    alive.current=true;
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function load(){
      if(document.hidden||writing.current)return;
      const sequence=++revision.current;
      try{
        const result=await api<Updates>(path,undefined,undefined,controller.signal);
        if(sequence===revision.current&&!controller.signal.aborted){setFiles(result.files);setError('');}
      }catch(e){
        if(sequence===revision.current&&!controller.signal.aborted){setFiles([]);setError((e as Error).message);}
      }
    }
    const schedule=()=>{clearTimeout(timer);timer=setTimeout(load,150);};
    void load();
    window.addEventListener('lumen-project-files',schedule);
    window.addEventListener('focus',schedule);
    document.addEventListener('visibilitychange',schedule);
    const fallback=embedded?setInterval(schedule,45000):undefined;
    return ()=>{alive.current=false;controller.abort();clearTimeout(timer);clearInterval(fallback);
      window.removeEventListener('lumen-project-files',schedule);window.removeEventListener('focus',schedule);
      document.removeEventListener('visibilitychange',schedule);};
  },[path,embedded]);
  const fresh=files.filter(f=>!f.deferred);
  const displayed=open?files:fresh;
  async function choose(action:'include'|'later'|'skip'){
    if(writing.current)return;
    writing.current=true;setBusy(true);setError('');++revision.current;
    try{
      if(action==='include'){
        const batch=displayed.slice(0,20);
        const text=draft.trim()||tr('Lies die ausgewählten neuen Projektdateien. Ergänze unsere bisherige Antwort dort, wo sich durch sie etwas ändert, und nenne die Quellen.');
        const attachments=batch.map(f=>({id:f.id,kind:'file',revision:f.revision,mode:'reference'}));
        const key=JSON.stringify([attachments,text]);
        if(request.current?.batch!==key)request.current={batch:key,id:crypto.randomUUID()};
        const next=await api<Task>('/tasks',{parent_id:task.id,attachments,idempotency_key:request.current.id,
          prompt:text});
        if(alive.current)select(next,draft.trim());
      }else{
        const result=await api<Updates>(path,{action,files:displayed.map(({id,revision})=>({id,revision}))});
        if(alive.current){setFiles(result.files);setOpen(false);}
      }
    }catch(e){
      if(alive.current){setError((e as Error).message);setFiles([]);window.dispatchEvent(new Event('lumen-project-files'));}
    }finally{writing.current=false;if(alive.current)setBusy(false);}
  }
  if(!files.length)return error?<p className="muted" role="status">{error}</p>:null;
  const deferred=files.length-fresh.length;
  return <aside className="project-file-updates" aria-label={tr('Neue Projektdateien')}>
    {!displayed.length?<button className="text-button" onClick={()=>setOpen(true)}><Files size={16}/>{tr('Zurückgestellte Dateien')} ({files.length})</button>:<>
      <strong><Files size={16}/>{displayed.length===1?tr('Eine neue Datei im Projekt'):tr('Neue Dateien im Projekt')+' ('+displayed.length+')'}</strong>
      <p>{displayed.slice(0,3).map(f=>f.title).join(' · ')}</p>
      {displayed.length>3&&<details><summary>{tr('Weitere Dateien')} ({displayed.length-3})</summary><ul>{displayed.slice(3).map(f=><li key={f.id}>{f.title}</li>)}</ul></details>}
      <p>{tr('Soll Lumen sie lesen und die bisherige Antwort ergänzen?')}</p>
      <div><button className="primary" disabled={busy} onClick={()=>void choose('include')}>{draft.trim()?tr('Frage mit Dateien senden'):displayed.length>20?tr('Erste 20 einbeziehen'):tr('Jetzt einbeziehen')}</button>
      <button className="text-button" disabled={busy} onClick={()=>void choose('later')}>{tr('Später')}</button>
      <button className="text-button" disabled={busy} onClick={()=>void choose('skip')}>{tr('Überspringen')}</button></div>
      {!!deferred&&!open&&<button className="text-button" onClick={()=>setOpen(true)}>{tr('Zurückgestellte Dateien')} ({deferred})</button>}
    </>}
  </aside>;
}
