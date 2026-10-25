import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { X } from "lucide-react";
type Project={id:string;title:string;revision:number;role:string};
export function DriveReuse({file,close,areas}:{areas?:string[];file:{id:string;name:string;version:number};close:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [projects,setProjects]=useState<Project[]>([]),[selected,setSelected]=useState("");
  const [query,setQuery]=useState(""),[next,setNext]=useState<number|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[result,setResult]=useState("");
  const [operation]=useState(()=>crypto.randomUUID());
  const url=new URL(`/?app=reader&file=${file.id}`,location.origin).href;
  useEffect(()=>{dialog.current?.showModal();},[]);
  useEffect(()=>{if(areas&&!areas.includes("projects"))return;const c=new AbortController();setProjects([]);setSelected("");setNext(null);
    const timer=setTimeout(()=>api<{items:Project[];next_offset:number|null}>("/project-collections?query="+encodeURIComponent(query),undefined,undefined,c.signal)
      .then(v=>{if(!c.signal.aborted){setProjects(v.items.filter(p=>p.role!=="reader"));setNext(v.next_offset);}})
      .catch(e=>{if(!c.signal.aborted)setError(e.message);}),150);
    return()=>{clearTimeout(timer);c.abort();};
  },[query,areas]);
  async function act(fn:()=>Promise<void>){setBusy(true);setError("");try{await fn();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <dialog ref={dialog} className="lf-dialog" onClose={close} onCancel={e=>{if(busy)e.preventDefault();}} aria-labelledby="drive-reuse-title">
    <div className="lf-dialogtitle"><h2 id="drive-reuse-title">{tr("In Lumen verwenden")}</h2><button disabled={busy} onClick={close} aria-label={tr("Schließen")}><X size={18}/></button></div>
    <p>{file.name} · {tr("Version")} {file.version}</p><p>{tr("Das Original bleibt in Drive. Verweise übernehmen keine zusätzlichen Zugriffsrechte.")}</p>
    {(!areas||areas.includes("projects"))&&<><label>{tr("Projekt suchen")}<input value={query} onChange={e=>setQuery(e.target.value)}/></label>
    <label>{tr("Projekt")}<select value={selected} onChange={e=>setSelected(e.target.value)}><option value="">{tr("Projekt auswählen")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>
    {next!==null&&<button disabled={busy} onClick={()=>void act(async()=>{const v=await api<{items:Project[];next_offset:number|null}>(`/project-collections?query=${encodeURIComponent(query)}&offset=${next}`);setProjects(p=>[...p,...v.items.filter(p=>p.role!=="reader")]);setNext(v.next_offset);})}>{tr("Weitere Projekte")}</button>}
    <button className="primary" disabled={busy||!selected} onClick={()=>void act(async()=>{const p=projects.find(p=>p.id===selected)!;const changed=await api<Project>(`/project-collections/${p.id}/links`,{revision:p.revision,kind:"file",resource_id:file.id});setProjects(rows=>rows.map(p=>p.id===changed.id?changed:p));setResult(tr("Im Projekt verknüpft."));})}>{tr("Zum Projekt hinzufügen")}</button></>}
    <hr/>{(!areas||areas.includes("notes"))&&<button disabled={busy} onClick={()=>void act(async()=>{const escaped=file.name.replace(/[\\[\]]/g,"\\$&");await api<{id:string}>("/documents",{kind:"note",title:file.name,body:`[${escaped}](${url})\n\n${tr("Drive-Original")} · ${tr("Version")} ${file.version}`,operation_id:operation});setResult(tr("Notiz mit Originalverweis erstellt."));setSelected("");})}>{tr("In neuer Notiz verlinken")}</button>}
    <button disabled={busy} onClick={()=>void act(async()=>{await navigator.clipboard.writeText(url);setResult(tr("Originalverweis kopiert."));})}>{tr("Originalverweis kopieren")}</button>
    {error&&<p role="alert" className="error">{error}</p>}{result&&<p role="status">{result}</p>}
  </dialog>;
}
