import { Suspense, useEffect, useRef, useState } from "react";
import { ArrowLeft,ArrowUpRight,BookOpen,FolderInput } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { later } from "./ui";
const Reader=later(()=>import("./reader"));

export function InboxAttachment({message,name,part,close}:{message:string;name:string;part:number;close:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null),intent=useRef(crypto.randomUUID()),pending=useRef(false);
  const [target,setTarget]=useState("reader"),[projects,setProjects]=useState<{id:string;title:string;revision:number}[]>([]),[project,setProject]=useState("");
  const [reading,setReading]=useState<string|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[result,setResult]=useState<{url:string;mode:string}|null>(null);
  useEffect(()=>{dialog.current?.showModal();return()=>dialog.current?.close();},[]);
  useEffect(()=>{
    if(target!=="project")return;
    const c=new AbortController();void api<typeof projects>("/inbox/projects",undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted){setProjects(v);setProject(v[0]?.id||"");}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();
  },[target]);
  return <dialog className={"li-handoff"+(reading?" li-attachment-reader":"")} ref={dialog} onCancel={e=>{if(busy)e.preventDefault();else close();}} onClose={close} aria-labelledby="li-attachment-title">
    {reading?<Suspense fallback={<p role="status">{tr("Reader wird geladen …")}</p>}><Reader fixed initialId={reading} canCreate={false} back={()=>setReading(null)} backLabel={tr("Zur Nachricht")}/></Suspense>:<><button disabled={busy} onClick={close}><ArrowLeft size={16}/>{tr("Zur Nachricht")}</button><h2 id="li-attachment-title">{name}</h2>
    {result?<><p className="li-notice">{tr("Die Kopie ist gespeichert. Der Rückweg zur Originalmail bleibt erhalten.")}</p>{target==="reader"?<button className="primary" onClick={()=>setReading(new URL(result.url).searchParams.get("file"))}><BookOpen size={16}/>{tr("Im Reader ansehen")}</button>:<a className="button primary" href={result.url} target="_blank" rel="noopener noreferrer">{tr("Öffnen")}<ArrowUpRight size={16}/></a>}</>:<>
    <p className="muted">{tr("Der Anhang wird als eigene Datei in deinem Drive gespeichert. Reader öffnet diese Kopie. Das Original bleibt im Postfach.")}</p>
    <label>{tr("Danach öffnen")}<select disabled={busy} value={target} onChange={e=>{setTarget(e.target.value);intent.current=crypto.randomUUID();setError("");}}><option value="reader">{tr("Lumen Reader")}</option><option value="drive">{tr("Drive")}</option><option value="project">{tr("Im Projekt verknüpfen")}</option></select></label>
    {target==="project"&&<><p className="muted">{tr("Das Projekt erhält einen Link auf die Drive-Kopie. Die Zugriffsrechte der Datei bleiben erhalten; andere Projektmitglieder erhalten dadurch keinen Zugriff auf dein Postfach oder deine privaten Dateien.")}</p><label>{tr("Projekt")}<select disabled={busy} value={project} onChange={e=>{setProject(e.target.value);intent.current=crypto.randomUUID();}}><option value="">{tr("Projekt auswählen")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label></>}
    {error&&<p role="alert" className="error">{error}</p>}
    <button className="primary" disabled={busy||(target==="project"&&!project)} onClick={async()=>{
      if(pending.current)return;pending.current=true;setBusy(true);setError("");
      try{const saved=await api<{url:string;mode:string}>("/inbox/messages/"+message+"/attachments/"+part+"/copy",{operation_id:intent.current,target,...(target==="project"?{project_id:project,project_revision:projects.find(p=>p.id===project)?.revision}:{})});setResult(saved);if(target==="reader")setReading(new URL(saved.url).searchParams.get("file"));}
      catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}
    }}>{target==="reader"?<BookOpen size={16}/>:<FolderInput size={16}/>} {tr(busy?"Anhang wird übernommen …":"Kopie speichern und öffnen")}</button></>}</>}
  </dialog>;
}
