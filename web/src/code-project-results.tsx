import {useEffect, useRef, useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export type ResultOffer={kind:'note'|'task'|'app';title:string;path:string;result_id:string};

export function ProjectResults({base,path,text,sha,ready,offers,open}:{base:string;path:string;text:string;sha:string|null;ready:boolean;offers:ResultOffer[];open:(path:string)=>void}){
 const [kind,setKind]=useState<'note'|'task'>('note'),[title,setTitle]=useState(path.split('/').pop()||''),[project,setProject]=useState('');
 const [targets,setTargets]=useState<{id:string;title:string}[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState<{kind:string;item:{id:string}}|null>(null);
 const intent=useRef({signature:'',key:''}),pending=useRef(false);
 useEffect(()=>{if(kind!=='task')return;const c=new AbortController();void api<{items:typeof targets}>(base+'/targets',undefined,undefined,c.signal).then(v=>setTargets(v.items)).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[kind,base]);
 async function save(){if(pending.current||!ready||!sha)return;pending.current=true;setBusy(true);setError('');try{const signature=JSON.stringify([kind,title,project,path,sha,text]);if(intent.current.signature!==signature)intent.current={signature,key:crypto.randomUUID()};setSaved(await api(base+'/result',{operation_id:intent.current.key,kind,path,sha256:sha,title,body:text,project_id:kind==='task'?project:null}));}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
 return <><h2>{tr('Ergebnisse in Lumen verwenden')}</h2><p className="cs-note">{tr('Wähle eine Projektdatei und prüfe den vollständigen Inhalt. Erst mit deinem Klick wird daraus eine neue Notiz oder Aufgabe.')}</p>
 {offers.length>0&&<div className="cs-job-list">{offers.map(offer=><button key={offer.result_id} onClick={()=>open(offer.path)}><span>{offer.title}</span><small>{offer.path}</small></button>)}</div>}
 {path&&ready?<section><p><strong>{path}</strong></p><pre className="cs-code">{text}</pre><fieldset disabled={busy||!!saved}><label>{tr('Speichern als')}<select value={kind} onChange={e=>setKind(e.target.value as 'note'|'task')}><option value="note">Lumen Notes</option><option value="task">{tr('Projektaufgabe')}</option></select></label><label>{tr('Titel')}<input value={title} onChange={e=>setTitle(e.target.value)}/></label>{kind==='task'&&<label>{tr('Projekt')}<select value={project} onChange={e=>setProject(e.target.value)}><option value="">{tr('Bitte auswählen')}</option>{targets.map(target=><option key={target.id} value={target.id}>{target.title}</option>)}</select></label>}<button className="primary" disabled={!title.trim()||kind==='task'&&!project} onClick={()=>void save()}>{tr(kind==='note'?'Als neue Notiz speichern':'Als neue Aufgabe speichern')}</button></fieldset>{saved&&<p role="status">{tr(saved.kind==='note'?'In Lumen Notes gespeichert.':'Aufgabe im Projekt gespeichert.')}</p>}</section>:<p className="cs-note">{tr('Öffne unter Dateien eine Textdatei und speichere deine Änderungen, um ihren Inhalt hier zu prüfen.')}</p>}
 {error&&<p role="alert" className="error">{error}</p>}</>;
}
