import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export type ApplicationOffer={id:string;kind:'note'|'task';title:string;body:string};

export function ResultReview({base,text,title:initialTitle,source,initialKind='note'}:{base:string;text:string;title:string;source?:{path:string;sha:string};initialKind?:'note'|'task'}){
 const [kind,setKind]=useState(initialKind),[title,setTitle]=useState(initialTitle),[project,setProject]=useState('');
 const [targets,setTargets]=useState<{id:string;title:string}[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState<{kind:string;item:{id:string}}|null>(null);
 const intent=useRef({signature:'',key:''}),pending=useRef(false);
 useEffect(()=>{if(kind!=='task')return;const c=new AbortController();void api<{items:typeof targets}>(base+'/targets',undefined,undefined,c.signal).then(v=>setTargets(v.items)).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[kind,base]);
 async function save(){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{const signature=JSON.stringify([kind,title,project,source,text]);if(intent.current.signature!==signature)intent.current={signature,key:crypto.randomUUID()};setSaved(await api(base+(source?'/result':'/app-result'),{operation_id:intent.current.key,kind,...(source?{path:source.path,sha256:source.sha}:{}),title,body:text,project_id:kind==='task'?project:null}));}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
 return <section className="cs-result-review"><h3>{tr('Ergebnis prüfen')}</h3>{source&&<p><strong>{source.path}</strong></p>}<pre className="cs-code">{text}</pre><fieldset disabled={busy||!!saved}><label>{tr('Speichern als')}<select value={kind} onChange={e=>setKind(e.target.value as 'note'|'task')}><option value="note">Lumen Notes</option><option value="task">{tr('Projektaufgabe')}</option></select></label><label>{tr('Titel')}<input value={title} onChange={e=>setTitle(e.target.value)}/></label>{kind==='task'&&<label>{tr('Projekt')}<select value={project} onChange={e=>setProject(e.target.value)}><option value="">{tr('Bitte auswählen')}</option>{targets.map(target=><option key={target.id} value={target.id}>{target.title}</option>)}</select></label>}<button className="primary" disabled={!title.trim()||kind==='task'&&!project} onClick={()=>void save()}>{tr(kind==='note'?'Als neue Notiz speichern':'Als neue Aufgabe speichern')}</button></fieldset>{saved&&<p role="status">{tr(saved.kind==='note'?'In Lumen Notes gespeichert.':'Aufgabe im Projekt gespeichert.')}</p>}{error&&<p role="alert" className="error">{error}</p>}</section>;
}

export function useApplicationResults(identity:string){
 const [offers,setOffers]=useState<ApplicationOffer[]>([]);
 useEffect(()=>{const event=(raw:Event)=>{const value=(raw as CustomEvent<{entry:string;status:string;offer:ApplicationOffer}>).detail;if(value?.entry===identity&&value.status==='result_offer'&&value.offer&&['note','task'].includes(value.offer.kind))setOffers(old=>[...old,value.offer]);};window.addEventListener('lumen-code-host',event);return()=>window.removeEventListener('lumen-code-host',event);},[identity]);
 return offers;
}

/** Gives an opened app the `window.lumen` Lumen Desktop gives it: a port for its offers, renewed so that a page the app
 *  loads next has one too. What arrives only becomes a card the person saves or not. */
export function connectApp(app:Window,origin:string,entry:string,arrived:()=>void){
 const timer=window.setInterval(()=>{if(app.closed){window.clearInterval(timer);return;}const channel=new MessageChannel();channel.port1.onmessage=({data})=>{const {kind,title,body}=data??{};
  if((kind!=='note'&&kind!=='task')||typeof title!=='string'||!title.trim()||typeof body!=='string')return;
  window.dispatchEvent(new CustomEvent('lumen-code-host',{detail:{entry,status:'result_offer',offer:{id:crypto.randomUUID(),kind,title,body}}}));arrived();};
  app.postMessage({lumen:'connect'},origin,[channel.port2]);},500);
 return()=>window.clearInterval(timer);
}
