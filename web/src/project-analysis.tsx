import {useEffect,useRef,useState} from 'react';
import {X} from 'lucide-react';
import {api,type Task} from './api';
import {tr} from './i18n';
import type {Project} from './project-collections';

type Source={id:string;kind:'file'|'note'|'conversation';revision:number;title:string|null;eligible:boolean;reason:string};
export function ProjectAnalysis({project,purpose,close,started,dirty}:{project:Project;purpose:'analysis'|'research';close:()=>void;started:(task:Task)=>void;dirty:(value:boolean)=>void}){
 const dialog=useRef<HTMLDialogElement>(null),intent=useRef({signature:'',id:''});
 const [question,setQuestion]=useState(''),[sources,setSources]=useState<Source[]>([]),[selection,setSelection]=useState<string[]>([]),[all,setAll]=useState(true),[next,setNext]=useState<number|null>(null),[revision,setRevision]=useState(project.revision),[loaded,setLoaded]=useState(false),[retry,setRetry]=useState(0),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const key=(source:Source)=>source.kind+':'+source.id;
 useEffect(()=>{dialog.current?.showModal();dialog.current?.querySelector("textarea")?.focus();},[]);
 useEffect(()=>{dirty(!!question.trim()||!!selection.length);return()=>dirty(false);},[question,selection,dirty]);
 useEffect(()=>{const c=new AbortController();setLoading(true);setError('');void api<{project:Project;items:Source[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources`,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted){setSources(value.items);setNext(value.next_offset);setRevision(value.project.revision);setLoaded(true);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setLoading(false);});return()=>c.abort();},[project.id,retry]);
 function leave(){if(!busy&&(!question.trim()&&!selection.length||confirm(tr('Ungespeicherte Änderungen verwerfen?'))))close();}
 async function start(){
  if(busy||loading||!loaded||!question.trim()||!all&&!selection.length)return;
  const chosen=all?[]:sources.filter(s=>selection.includes(key(s))).map(({id,kind,revision})=>({id,kind,revision}));
  const value={revision,question:question.trim(),sources:chosen,project_chat:true,purpose};
  const signature=JSON.stringify(value);if(intent.current.signature!==signature)intent.current={signature,id:crypto.randomUUID()};
  setBusy(true);setError('');try{const result=await api<{task:Task}>(`/project-collections/${project.id}/questions`,{...value,request_id:intent.current.id});dirty(false);started(result.task);}catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 return <dialog ref={dialog} className="lp-editor" aria-label={tr(purpose==='research'?'Recherche starten':'Quellen analysieren oder vergleichen')} onCancel={e=>{e.preventDefault();leave();}}>
  <button className="lp-editor-close" aria-label={tr('Schließen')} disabled={busy} onClick={leave}><X size={18}/></button>
  <form onSubmit={e=>{e.preventDefault();void start();}}><header><h2>{tr(purpose==='research'?'Recherche starten':'Quellen analysieren oder vergleichen')}</h2><p className="muted">{project.title}</p></header>
   <label>{tr(purpose==='research'?'Was soll Lumen recherchieren?':'Was möchtest du herausfinden?')}<textarea autoFocus rows={5} maxLength={12000} disabled={busy} value={question} onChange={e=>setQuestion(e.target.value)} placeholder={tr(purpose==='research'?'Thema, Ziel und gewünschte Schwerpunkte …':'Zum Beispiel: Vergleiche Kosten, Leistungen und offene Fragen dieser Angebote.')}/></label>
   <fieldset className="lp-analysis-sources" disabled={busy||loading}><legend>{tr('Projektquellen')}</legend><label className="lp-check"><input type="radio" name="analysis-source-mode" checked={all} onChange={()=>setAll(true)}/>{tr('Alle freigegebenen Projektquellen')}</label><label className="lp-check"><input type="radio" name="analysis-source-mode" checked={!all} onChange={()=>setAll(false)}/>{tr('Quellen gezielt auswählen')}</label>
    {!all&&<>{sources.map(source=><label className="lp-check" key={key(source)}><input type="checkbox" disabled={!source.eligible} checked={selection.includes(key(source))} onChange={e=>{if(e.target.checked&&selection.length>=20){setError(tr('Bitte höchstens 20 Quellen auswählen.'));return;}setSelection(old=>e.target.checked?[...old,key(source)]:old.filter(k=>k!==key(source)));}}/><span>{source.title||tr('Inhalt nicht mehr verfügbar')}<small className="muted">{source.revision!==null&&<> · {tr('Version')} {source.revision}</>}{!source.eligible?' · '+tr(source.reason):''}</small></span></label>)}{!sources.length&&<p className="muted">{tr('Noch keine Projektquellen vorhanden.')}</p>}{next!==null&&<button type="button" onClick={async()=>{setLoading(true);setError('');try{const page=await api<{project:Project;items:Source[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources?offset=${next}`);if(page.project.revision!==revision)throw Error(tr('Projekt inzwischen geändert. Bitte die Einrichtung neu öffnen.'));setSources(old=>[...old,...page.items]);setNext(page.next_offset);}catch(e){setError((e as Error).message);}finally{setLoading(false);}}}>{tr('Weitere Quellen')}</button>}</>}
   </fieldset>
   <p className="muted">{tr(purpose==='research'?'Lumen darf öffentliche Webseiten als zusätzliche Belege lesen. Das Ergebnis bleibt mit seinen Quellen als Recherche im Projekt erhalten.':'Lumen verwendet die gewählten Projektquellen und nennt seine Belege. Das Ergebnis bleibt als Analyse und nutzbare Projektquelle erhalten.')}</p>
   {!loaded&&!loading&&<button type="button" onClick={()=>setRetry(n=>n+1)}>{tr('Erneut versuchen')}</button>}{loading&&<p role="status">{tr('Quellen werden geladen …')}</p>}{error&&<p className="error" role="alert">{error}</p>}
   <div className="lp-editor-actions"><button type="button" disabled={busy} onClick={leave}>{tr('Abbrechen')}</button><button className="primary" disabled={busy||loading||!loaded||!question.trim()||!all&&!selection.length}>{tr(busy?'Wird gestartet …':purpose==='research'?'Recherche starten':'Analyse starten')}</button></div>
  </form>
 </dialog>;
}
