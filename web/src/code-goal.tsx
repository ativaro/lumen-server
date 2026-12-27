import {useEffect,useRef,useState} from 'react';
import {Sparkles} from 'lucide-react';
import {api,type Task} from './api';
import {ProviderNote} from './conversations';
import {tr} from './i18n';
import type {CreationKind} from './code-library';

export type Recommendation={kind:CreationKind;title:string;prompt:string;reason:string;checks:string[]};
const terminal=new Set(['completed','cancelled','failed','interrupted']);
export function GoalEntry({goal,change,accept,manual}:{goal:string;change:(v:string)=>void;accept:(v:Recommendation)=>void;manual:()=>void}){
 const [task,setTask]=useState<Task|null>(null),[plan,setPlan]=useState<Recommendation|null>(null),[error,setError]=useState(''),[sending,setSending]=useState(false),[submitted,setSubmitted]=useState('');
 const pending=useRef(false),intent=useRef({goal:'',key:''}),alive=useRef(true);
 const working=!!task&&!terminal.has(task.state),stale=submitted!==goal;
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
 useEffect(()=>{if(!task||terminal.has(task.state)&&task.state!=='completed')return;
  const c=new AbortController();let loading=false;const poll=async()=>{if(loading)return;loading=true;try{
   const t=await api<Task>('/tasks/'+task.id,undefined,undefined,c.signal);if(c.signal.aborted)return;setTask(t);
   if(t.state==='completed'){const p=await api<Recommendation>('/code-library/creation-plan/'+t.id,undefined,undefined,c.signal);if(!c.signal.aborted)setPlan(p);}
   else if(terminal.has(t.state)){intent.current={goal:'',key:''};setError(tr(t.error||'Kein Vorschlag erstellt. Dein Ziel bleibt erhalten.'));}
  }catch(e){if(!c.signal.aborted){setError((e as Error).message);intent.current={goal:'',key:''};setTask(null);}}finally{loading=false;}};
  void poll();const timer=setInterval(()=>{if(!terminal.has(task.state))void poll();},1000);return()=>{c.abort();clearInterval(timer);};
 },[task?.id,task?.state]);
 async function suggest(){if(pending.current)return;pending.current=true;setSending(true);setError('');setPlan(null);setSubmitted(goal);
  if(intent.current.goal!==goal)intent.current={goal,key:crypto.randomUUID()};
  try{const t=await api<Task>('/code-library/creation-plan',{goal,idempotency_key:intent.current.key});if(alive.current)setTask(t);}
  catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setSending(false);}
 }
 return <section className="lc-goal"><h1>{tr('Was möchtest du erreichen?')}</h1><p className="muted">{tr('Beschreibe dein Ziel. Lumen schlägt dir den passenden Helfer vor.')}</p>
 <label>{tr('Dein Ziel')}<textarea rows={4} value={goal} disabled={working||sending} onChange={e=>{change(e.target.value);setError('');}}/></label>
 <div className="lc-actions"><button className="primary" disabled={working||sending||!goal.trim()} onClick={()=>void suggest()}><Sparkles size={17}/>{tr('Vorschlag erstellen')}</button><button disabled={sending||working} onClick={manual}>{tr('Selbst auswählen')}</button>{working&&<button onClick={()=>void api('/tasks/'+task!.id+'/cancel',{}).catch(e=>setError(e.message))}>{tr('Stoppen')}</button>}</div>
 <p className="muted">{tr('Nur dein Ziel geht an deine eingerichtete KI. Dieser Vorschlag führt nichts aus und erteilt keine Zugriffsrechte.')}</p>
 {working&&<p role="status">{tr('Lumen sucht die passende Form für dein Ziel …')}</p>}{working&&<ProviderNote task={task!}/>}{error&&<p className="error" role="alert">{error}</p>}
 {plan&&<section className="lc-create-review" aria-label={tr('Lumens Vorschlag')}><p className="eyebrow">{tr('Lumens Vorschlag')}</p><h2>{plan.title}</h2><p>{plan.reason}</p><h3>{tr('Daran prüfen wir das Ergebnis')}</h3><ul>{plan.checks.map((c,i)=><li key={i}>{c}</li>)}</ul>{stale?<p role="status">{tr('Dein Ziel wurde geändert. Bitte einen neuen Vorschlag erstellen.')}</p>:<button className="primary" onClick={()=>accept(plan)}>{tr(plan.kind==='automation'?'Automation entwerfen':'Vorschlag bearbeiten')}</button>}</section>}
 </section>;
}
