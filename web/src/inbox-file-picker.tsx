import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,Check,File as FileIcon,FolderOpen,Search,Upload,X} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {DriveFolders,type DriveFolder} from './drive-folders';
export type DriveMailFile={id:string;name:string;size:number;revision:number;version:number;folder_id:string|null};
type Page={items:DriveMailFile[];folders:DriveFolder[];next:string|null};
export function InboxFilePicker({busy,error,onLocal,onDrive,close}:{busy:boolean;error:string;onLocal:(files:File[])=>void;onDrive:(files:DriveMailFile[])=>Promise<boolean>;close:()=>void}){
 const dialog=useRef<HTMLDialogElement>(null),local=useRef<HTMLInputElement>(null),directory=useRef<HTMLInputElement>(null),search=useRef<HTMLInputElement>(null);
 const [rows,setRows]=useState<DriveMailFile[]>([]),[folders,setFolders]=useState<DriveFolder[]>([]),[folder,setFolder]=useState(''),[query,setQuery]=useState(''),[next,setNext]=useState<string|null>(null);
 const [chosen,setChosen]=useState<DriveMailFile[]>([]),[loading,setLoading]=useState(false),[problem,setProblem]=useState(''),[denied,setDenied]=useState(false),[reload,setReload]=useState(0);
 const request=useRef<AbortController|null>(null),generation=useRef(0);
 useEffect(()=>{dialog.current?.showModal();directory.current?.setAttribute('webkitdirectory','');search.current?.focus();return()=>request.current?.abort();},[]);
 async function load(after?:string){
  request.current?.abort();const c=new AbortController();request.current=c;const token=++generation.current;setLoading(true);setProblem('');setDenied(false);
  try{const page=await api<Page>('/inbox/drive?'+new URLSearchParams({query,...(folder?{folder}:{}),...(after?{after}: {})}),undefined,undefined,c.signal);
   if(c.signal.aborted||token!==generation.current)return;setRows(old=>after?[...old,...page.items]:page.items);if(!after)setFolders(page.folders);setNext(page.next);
  }catch(e){if(!c.signal.aborted){setProblem((e as Error).message);setDenied((e as Error&{status?:number}).status===403);}}finally{if(!c.signal.aborted)setLoading(false);}
 }
 useEffect(()=>{setRows([]);setNext(null);const timer=setTimeout(()=>void load(),query?180:0);return()=>{clearTimeout(timer);request.current?.abort();};},[folder,query,reload]);
 const current=folders.find(row=>row.id===folder);
 function pick(files:FileList|null){const items=Array.from(files||[]);if(items.length){onLocal(items);close();}}
 return <dialog ref={dialog} className="li-file-picker" aria-labelledby="inbox-files-title" onCancel={e=>{e.preventDefault();if(!busy)close();}}>
  <header><div><h2 id="inbox-files-title">{tr('Anhänge hinzufügen')}</h2><p>{tr('Dateien aus Drive oder von deinem Gerät. Originale bleiben unverändert.')}</p></div><button type="button" disabled={busy} onClick={close} aria-label={tr('Schließen')}><X size={18}/></button></header>
  <div className="li-file-picker-local"><button type="button" disabled={busy} onClick={()=>local.current?.click()}><Upload size={17}/>{tr('Dateien vom Gerät')}</button>{'webkitdirectory' in HTMLInputElement.prototype&&<button type="button" disabled={busy} onClick={()=>directory.current?.click()}><FolderOpen size={17}/>{tr('Ordner vom Gerät')}</button>}<small>{tr('Ordner werden als einzelne Dateien angehängt.')}</small></div>
  <input hidden type="file" multiple ref={local} onChange={e=>pick(e.target.files)}/><input hidden type="file" multiple ref={directory} onChange={e=>pick(e.target.files)}/>
  <div className="li-file-picker-search"><label><Search size={17}/><input ref={search} type="search" disabled={busy} placeholder={tr('Drive durchsuchen …')} aria-label={tr('Drive durchsuchen')} maxLength={200} value={query} onChange={e=>setQuery(e.target.value)}/></label></div>
  {(error||problem)&&<p role="alert" className="error">{error||problem} {problem&&<button type="button" disabled={busy||loading} onClick={()=>setReload(v=>v+1)}>{tr('Erneut laden')}</button>}{denied&&<a href='?app=devices' target='_blank' rel='noreferrer'>{tr('Gerätefreigaben öffnen')}</a>}</p>}
  <fieldset disabled={busy} className="li-file-picker-body"><aside><button type="button" aria-pressed={!folder} onClick={()=>{setFolder('');setQuery('');}}><FolderOpen size={17}/>Lumen Drive</button><DriveFolders folders={folders} current={folder} select={id=>{setFolder(id);setQuery('');}}/></aside>
   <section aria-label={tr('Dateien in Drive')} aria-busy={loading}><div className="li-file-picker-path">{folder&&!query&&<button type="button" onClick={()=>setFolder(current?.parent_id||'')} aria-label={tr('Übergeordneter Ordner')}><ArrowLeft size={16}/></button>}<strong>{query?tr('Suchergebnisse'):current?.name||'Lumen Drive'}</strong></div>
    {[...rows].sort((a,b)=>a.name.localeCompare(b.name)).map(file=>{const selected=chosen.some(row=>row.id===file.id);return <button type="button" key={file.id} className="li-file-picker-row" aria-pressed={selected} onClick={()=>setChosen(old=>selected?old.filter(row=>row.id!==file.id):[...old,file])}><span className="li-file-picker-check">{selected&&<Check size={15}/>}</span><FileIcon size={18}/><span>{file.name}<small>{new Intl.NumberFormat(undefined,{style:'unit',unit:'kilobyte',maximumFractionDigits:1}).format(file.size/1024)} · {tr('Version')} {file.version}</small></span></button>;})}
    {loading&&<p role="status">{tr('Dateien werden geladen …')}</p>}{!loading&&!rows.length&&!problem&&<p className="muted">{tr(query?'Keine passenden Dateien.':'Keine Dateien in diesem Ordner.')}</p>}{next&&<button type="button" disabled={loading} onClick={()=>void load(next)}>{tr('Mehr laden')}</button>}
   </section></fieldset>
  {!!chosen.length&&<div className="li-file-picker-selected li-compose-files" aria-label={tr('Ausgewählte Anhänge')}>{chosen.map(file=><span key={file.id}>{file.name}<button type="button" disabled={busy} aria-label={tr('Auswahl entfernen')+': '+file.name} onClick={()=>setChosen(old=>old.filter(row=>row.id!==file.id))}><X size={14}/></button></span>)}</div>}
  <footer><span>{chosen.length?chosen.length+' '+tr('Dateien ausgewählt'):tr('Drive-Dateien werden als Kopien im Entwurf gespeichert.')}</span><button type="button" disabled={busy} onClick={close}>{tr('Abbrechen')}</button><button type="button" className="primary" disabled={busy||!chosen.length} onClick={()=>void onDrive(chosen).then(ok=>{if(ok)close();})}>{tr(busy?'Wird angehängt …':'Anhängen')}{chosen.length>0?' · '+chosen.length:''}</button></footer>
 </dialog>;
}
