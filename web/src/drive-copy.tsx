import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { counted, tr } from "./i18n";
import { X } from "lucide-react";
type File={id:string;name:string;revision:number};
const copyName=(name:string)=>{const dot=name.lastIndexOf(".");return(dot>0?name.slice(0,dot):name)+" · "+tr("Kopie")+(dot>0?name.slice(dot):"");};
export function DriveCopy({files,close,copied}:{files:File[];close:()=>void;copied:(id:string)=>Promise<void>}){
  const dialog=useRef<HTMLDialogElement>(null),receipts=useRef(new Map<string,string>());
  const [name,setName]=useState(copyName(files[0].name)),[folder,setFolder]=useState("");
  const [folders,setFolders]=useState<{id:string;name:string}[]>([]),[done,setDone]=useState<string[]>([]);
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  useEffect(()=>{dialog.current?.showModal();const c=new AbortController();
    api<typeof folders>("/file-destinations?personal=true",undefined,undefined,c.signal).then(setFolders).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[]);
  async function copy(){setBusy(true);setError("");try{
    for(const f of files.filter(f=>!done.includes(f.id))){const targetName=files.length===1?name:copyName(f.name),key=JSON.stringify([f.id,f.revision,folder,targetName]);
      let id=receipts.current.get(key);if(!id){id=crypto.randomUUID();receipts.current.set(key,id);}
      try{await api(`/files/${f.id}/copy`,{operation_id:id,revision:f.revision,name:targetName,folder_id:folder||null});}
      catch(e){throw Error(f.name+": "+(e as Error).message);}
      setDone(ids=>[...ids,f.id]);await copied(f.id);
    }
  }catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <dialog ref={dialog} className="lf-dialog" aria-labelledby="drive-copy-title" onClose={close} onCancel={e=>{if(busy)e.preventDefault();}}>
    <header className="lf-dialogtitle"><h2 id="drive-copy-title">{tr("In Drive kopieren")}</h2><button disabled={busy} onClick={close} aria-label={tr("Schließen")}><X size={18}/></button></header>
    <p>{counted(files.length, "1 Datei ausgewählt. Das Original bleibt unverändert.", "Dateien ausgewählt. Die Originale bleiben unverändert.")}</p>
    {files.length===1&&<label>{tr("Neuer Dateiname")}<input value={name} disabled={busy||done.length>0} onChange={e=>setName(e.target.value)} maxLength={200} required/></label>}
    <label>{tr("Zielordner in deinem Drive")}<select value={folder} disabled={busy||done.length>0} onChange={e=>setFolder(e.target.value)}><option value="">{tr("Ohne Ordner")}</option>{folders.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}</select></label>
    {done.length>0&&<p role="status">{done.length} / {counted(files.length, "1 Datei kopiert.", "Dateien kopiert.")}</p>}{error&&<p role="alert" className="error">{error}</p>}
    <footer><button disabled={busy} onClick={close}>{tr("Schließen")}</button><button className="primary" disabled={busy||done.length===files.length||!name.trim()} onClick={()=>void copy()}>{tr(busy?"Wird kopiert …":"Kopieren")}</button></footer>
  </dialog>;
}
