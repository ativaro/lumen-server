import {useEffect,useRef,useState} from "react";
import {api,type Task} from "./api";
import {tr} from "./i18n";
import type {Project} from "./project-collections";
type Source={id:string;kind:string;title:string|null;revision:number|null;eligible:boolean;reason:string};
type Page={project:Project;items:Source[];next_offset:number|null};
export function ProjectQuestion({project,question,close,opened}:{project:Project;question:string;close:()=>void;opened:(task:Task)=>void}) {
 const dialog=useRef<HTMLDialogElement>(null),requestId=useRef(crypto.randomUUID());
 const [data,setData]=useState<Page|null>(null),[selected,setSelected]=useState<string[]>([]),[error,setError]=useState(""),[busy,setBusy]=useState(false);
 const key=(s:Source)=>s.kind+":"+s.id;
 useEffect(()=>{dialog.current?.showModal();const c=new AbortController();api<Page>(`/project-collections/${project.id}/question-sources`,undefined,undefined,c.signal).then(setData).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[project.id]);
 async function load(offset=0){setBusy(true);setError("");try{const next=await api<Page>(`/project-collections/${project.id}/question-sources?offset=${offset}`);if(offset&&next.project.revision!==data?.project.revision)throw Error(tr("Projekt inzwischen geändert. Bitte Quellen neu laden."));setData(old=>({...next,items:offset?[...(old?.items||[]),...next.items]:next.items}));if(!offset)setSelected([]);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 async function ask(){if(!data||busy)return;setBusy(true);setError("");try{const result=await api<{task:Task}>(`/project-collections/${project.id}/questions`,{request_id:requestId.current,revision:data.project.revision,question,sources:data.items.filter(s=>selected.includes(key(s))).map(({id,kind,revision})=>({id,kind,revision}))});opened(result.task);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 return <dialog ref={dialog} className="lp-editor" aria-label={tr("Frage mit Projektquellen")} onCancel={e=>{e.preventDefault();if(!busy)close();}}><form onSubmit={e=>{e.preventDefault();void ask();}}>
 <h2>{tr("Frage mit Projektquellen")}</h2><p>{question}</p><p>{tr("Wähle bis zu 20 Quellen. Zugriffsrechte, KI-Freigaben und Versionen werden beim Senden erneut geprüft.")}</p>
 {data?.items.map(s=><label className="lp-check" key={key(s)}><input type="checkbox" disabled={busy||!s.eligible||selected.length>=20&&!selected.includes(key(s))} checked={selected.includes(key(s))} onChange={e=>setSelected(old=>e.target.checked?[...old,key(s)]:old.filter(id=>id!==key(s)))}/><span>{s.title||tr("Inhalt nicht mehr verfügbar")}<small>{s.reason?tr(s.reason):tr(s.kind==="conversation"?"Frühere KI-Analyse, kein unabhängiger Originalbeleg":"Als Quelle verfügbar")}</small></span></label>)}
 {data&&!data.items.length&&<p>{tr("Noch keine Quellen zugeordnet.")}</p>}
 {data?.next_offset!=null&&<button type="button" disabled={busy} onClick={()=>void load(data.next_offset!)}>{tr("Weitere Inhalte")}</button>}
 <p>{tr(data?.project.role==="reader"||data?.project.archived?"Das Gespräch bleibt privat und wird nicht in diesem schreibgeschützten Projekt gespeichert.":"Das Gespräch bleibt privat und wird im Projekt referenziert. Die Projektfreigabe gibt keinen Zugriff auf die Antwort.")}</p>
 {error&&<p role="alert" className="error">{error}<button type="button" disabled={busy} onClick={()=>void load()}>{tr("Quellen neu laden")}</button></p>}
 <footer className="lp-editor-actions"><button type="button" disabled={busy} onClick={close}>{tr("Abbrechen")}</button><button disabled={busy||!data}>{tr(selected.length?"Mit Quellen fragen":"Ohne Quellen fragen")}</button></footer>
 </form></dialog>;
}
