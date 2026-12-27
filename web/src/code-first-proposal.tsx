import {useEffect,useRef,useState} from 'react';
import {Sparkles} from 'lucide-react';
import {api,type Task} from './api';
import {ProviderNote} from './conversations';
import {tr} from './i18n';
import type {SentencePlan} from './code-sentence-plan';

const terminal=new Set(['completed','failed','cancelled','interrupted']);
export function FirstProposal({request,change,plan,propose,disabled=false,automatic=false,started,context=''}:{request:string;change:(v:string)=>void;plan:SentencePlan;propose:(value:SentencePlan,request:string,signature:string)=>void;disabled?:boolean;automatic?:boolean;started:()=>void;context?:string}){
 const [task,setTask]=useState<Task|null>(null),[sending,setSending]=useState(false),[stopping,setStopping]=useState(false),[error,setError]=useState(''),[ready,setReady]=useState(false),[retry,setRetry]=useState(0);
 const live=useRef(true),pending=useRef(false),intent=useRef({request:'',key:''}),submitted=useRef({request:'',signature:''}),current=useRef({request,propose}),ignored=useRef(new Set<string>());
 current.current={request,propose};
 const working=!!task&&!terminal.has(task.state)&&!ignored.current.has(task.id);
 useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
 useEffect(()=>{
  if(!task||['failed','cancelled','interrupted'].includes(task.state)||ignored.current.has(task.id))return;
  const c=new AbortController(),sent=submitted.current;let loading=false,done=false;
  async function poll(){if(loading||done)return;loading=true;
   try{
    const t=await api<Task>('/tasks/'+task!.id,undefined,undefined,c.signal);if(c.signal.aborted||!live.current)return;setTask(t);
    if(t.state==='completed'){
     const value=await api<SentencePlan>('/code-library/block-proposal/'+t.id,undefined,undefined,c.signal);
     if(c.signal.aborted||!live.current||ignored.current.has(t.id))return;
     if(current.current.request!==sent.request)throw Error(tr('Dein Ziel wurde geändert. Der frühere Vorschlag wird nicht übernommen.'));
     current.current.propose(value,sent.request,sent.signature);setReady(true);setError('');done=true;
    }else if(terminal.has(t.state)){setError(t.error||tr('Kein Entwurf erstellt. Dein Ziel und deine Bausteine bleiben erhalten.'));done=true;}
   }catch(e){if(!c.signal.aborted&&live.current){setError((e as Error).message);if(task?.state==='completed')done=true;}}
   finally{loading=false;}
  }
  void poll();const timer=setInterval(()=>void poll(),1000);return()=>{c.abort();clearInterval(timer);};
 },[task?.id,task?.state,retry]);
 async function suggest(){
  if(pending.current||disabled||working||stopping||!request.trim())return;
  pending.current=true;setSending(true);setError('');setReady(false);
  if(intent.current.request!==request||task&&terminal.has(task.state)||task&&ignored.current.has(task.id))intent.current={request,key:crypto.randomUUID()};
  submitted.current={request,signature:JSON.stringify(plan)};setTask(null);
  try{const value=await api<Task>('/code-library/block-proposal',{request:context+request,idempotency_key:intent.current.key});if(live.current)setTask(value);}
  catch(e){if(live.current)setError((e as Error).message);}
  finally{pending.current=false;if(live.current)setSending(false);}
 }
 useEffect(()=>{if(automatic){started();void suggest();}},[automatic]);
 async function stop(){
  if(!task||stopping)return;ignored.current.add(task.id);setStopping(true);setReady(false);
  try{await api('/tasks/'+task.id+'/cancel',{});const value=await api<Task>('/tasks/'+task.id);if(live.current)setTask(value);}
  catch(e){if(live.current)setError((e as Error).message);}
  finally{if(live.current)setStopping(false);}
 }
 return <section className="lc-goal" aria-label={tr('Automation aus einem Ziel entwerfen')}>
  <label>{tr('Was soll passieren?')}<textarea rows={4} value={request} disabled={disabled||sending||working} onChange={e=>{change(e.target.value);setError('');setReady(false);}}/></label>
  <div className="lc-actions"><button type="button" disabled={disabled||sending||working||stopping||!request.trim()} onClick={()=>void suggest()}><Sparkles size={17}/>{tr('Entwurf vorschlagen')}</button>{working&&<button type="button" disabled={stopping} onClick={()=>void stop()}>{tr('Stoppen')}</button>}{task?.state==='completed'&&error&&!ignored.current.has(task.id)&&<button type="button" disabled={disabled} onClick={()=>setRetry(v=>v+1)}>{tr('Ergebnis erneut laden')}</button>}</div>
  <p className="muted">{tr('Beschreibe Auslöser und Ergebnis oder stelle die Bausteine selbst zusammen. Ein neuer Vorschlag ersetzt den Entwurf nur, wenn du ihn währenddessen nicht änderst.')}</p>
  <p className="muted">{tr('Nur diese Beschreibung geht an deine eingerichtete KI. Quellen und Ziele wählst du danach. Vorschlagen und Speichern führen den Ablauf nicht aus.')}</p>
  {(sending||working)&&<p role="status">{tr('Lumen entwirft Auslöser und Bausteine …')}</p>}{working&&<ProviderNote task={task!}/>}{stopping&&<p role="status">{tr('Vorschlag wird gestoppt …')}</p>}
  {ready&&<p role="status">{tr('Der Entwurf ist bereit. Prüfe und bearbeite jetzt die Bausteine.')}</p>}{task&&ignored.current.has(task.id)&&!stopping&&<p role="status">{tr('Vorschlag nicht übernommen. Dein Entwurf bleibt erhalten.')}</p>}
  {error&&<p className="error" role="alert">{error}</p>}
 </section>;
}
