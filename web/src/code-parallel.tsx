import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export function CodeParallel({id,title,close,select}:{id:string;title:string;close:()=>void;select:(id:string)=>void}){
 const [name,setName]=useState(title+' · Variante'),[branch,setBranch]=useState('lumen/variante'),[operation]=useState(()=>crypto.randomUUID());
 const [links,setLinks]=useState<{source:{id:string;title:string}|null;children:{id:string;title:string}[]}>({source:null,children:[]});
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[conflicts,setConflicts]=useState<string[]>([]),[merged,setMerged]=useState(false);
 const dialog=useRef<HTMLDialogElement>(null);
 useEffect(()=>{dialog.current?.showModal();return()=>dialog.current?.close();},[]);
 const base='/code-library/'+id+'/runtime';
 useEffect(()=>{const c=new AbortController();void api<typeof links>(base+'/parallel',undefined,undefined,c.signal).then(setLinks).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[base]);
 async function run(action:()=>Promise<void>){setBusy(true);setError('');try{await action();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 return <dialog ref={dialog} className="cs-parallel" aria-labelledby="parallel-title" onCancel={close}><h2 id="parallel-title">{tr('Parallel arbeiten')}</h2><p>{tr('Eine eigene Kopie mit eigenem Git-Branch, Gespräch und Ausführungsziel. Das Ausgangsprojekt bleibt erhalten.')}</p>
  {error&&<p className="error" role="alert">{error}</p>}
  <form onSubmit={e=>{e.preventDefault();void run(async()=>{const value=await api<{id:string}>(base+'/fork',{title:name,branch,operation_id:operation});select(value.id);close();});}}><fieldset disabled={busy}><label>{tr('Name')}<input value={name} required maxLength={160} onChange={e=>setName(e.target.value)}/></label><label>{tr('Neuer Arbeitsbranch')}<input value={branch} required maxLength={200} onChange={e=>setBranch(e.target.value)}/></label><button className="primary">{tr(busy?'Kopie wird vorbereitet …':'Getrennte Kopie erstellen')}</button></fieldset></form>
  {links.source&&<section><h3>{tr('Ausgangsprojekt')}: {links.source.title}</h3><button disabled={busy} onClick={()=>select(links.source!.id)}>{tr('Öffnen')}</button><button disabled={busy} onClick={()=>void run(async()=>{const result=await api<{merged:boolean;conflicts:string[]}>('/code-library/'+links.source!.id+'/runtime/merge-fork',{other:id});setConflicts(result.conflicts);setMerged(result.merged);})}>{tr('Änderungen ins Ausgangsprojekt übernehmen')}</button>{merged&&<p role="status">{tr('Dateiänderungen übernommen. Git-Commit und Veröffentlichung bleiben separate Schritte.')}</p>}{!!conflicts.length&&<div role="alert"><p>{tr('Konflikte zuerst auflösen. Es wurde nichts übernommen.')}</p><ul>{conflicts.map(path=><li key={path}>{path}</li>)}</ul></div>}</section>}
  {!!links.children.length&&<section><h3>{tr('Vorhandene Arbeitskopien')}</h3>{links.children.map(child=><button key={child.id} onClick={()=>select(child.id)}>{child.title}</button>)}</section>}
  <button disabled={busy} onClick={close}>{tr('Schließen')}</button>
 </dialog>;
}
