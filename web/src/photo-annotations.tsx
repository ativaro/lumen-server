import { useEffect, useState } from "react";
import { api, type Task } from "./api";
import { locale, tr } from "./i18n";
import { FaceCover, PersonEditor, personLabel, type Person } from "./photo-discover";
import type { Photo } from "./photos";

type Annotations={analysis:{categories:{category:string}[];revision:number;analyzed_at:string}|null;faces:{id:string;person_id:string;box:number[];hidden:boolean;name:string;revision:number}[]};
export default function PhotoAnnotations({photo,writable,changed,revision,openTask}:{photo:Photo;writable:boolean;changed:()=>void;revision:number;openTask:(task:Task)=>void}) {
  const [data,setData]=useState<Annotations|null>(null),[error,setError]=useState(""),[busy,setBusy]=useState(false),[editing,setEditing]=useState<Person|null>(null),[categories,setCategories]=useState<{key:string;label:string}[]>([]);
  useEffect(()=>{const c=new AbortController();Promise.all([api<Annotations>(`/photos/discover/photo/${photo.id}`,undefined,undefined,c.signal),api<{categories:{key:string;label:string}[]}>(`/photos/discover?workspace=${photo.workspace_id}`,undefined,undefined,c.signal)]).then(([a,b])=>{if(!c.signal.aborted){setData(a);setCategories(b.categories);setError("");}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[photo.id,revision]);
  async function action(run:()=>Promise<unknown>){setBusy(true);setError("");try{await run();changed();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <section className="photos-annotations"><h3>{tr("Personen und Motive")}</h3>
    {data&&!data.analysis&&<><p>{tr("Für dieses Foto liegen noch keine Erkennungsergebnisse vor.")}</p>{writable&&<button disabled={busy} onClick={()=>void action(async()=>openTask(await api<Task>(`/photos/discover/analyze/${photo.id}`,{request_id:crypto.randomUUID()})))}>{tr("Dieses Foto analysieren")}</button>}</>}
    {data?.analysis&&<><p>{tr("Analysiert am")}: {new Date(data.analysis.analyzed_at).toLocaleString(locale())}</p><details><summary>{tr("Motive prüfen")}</summary>{categories.map(c=><label className="photos-motif-choice" key={c.key}><input type="checkbox" disabled={!writable} aria-disabled={busy||!writable} checked={data.analysis!.categories.some(x=>x.category===c.key)} onChange={e=>{if(busy)return;const values=data.analysis!.categories.map(x=>x.category).filter(x=>x!==c.key);if(e.target.checked)values.push(c.key);void action(()=>api(`/photos/discover/photo/${photo.id}/categories`,{categories:values,revision:data.analysis!.revision},"PUT"));}}/>{tr(c.label)}</label>)}</details>
      <div className="photos-annotation-faces">{data.faces.filter(face=>!face.hidden).map(face=><div key={face.id}><FaceCover file={photo.id} box={face.box}/><span>{personLabel(face)}</span>{writable&&<><button disabled={busy} onClick={()=>setEditing({id:face.person_id,name:face.name,revision:face.revision,count:1,cover_id:photo.id,box:face.box})}>{tr("Benennen")}</button><button disabled={busy} onClick={()=>void action(()=>api(`/photos/discover/faces/${face.id}`,{previous_person:face.person_id,revision:face.revision},"PATCH"))}>{tr("Als eigene Person trennen")}</button><button disabled={busy} onClick={()=>void action(()=>api(`/photos/discover/faces/${face.id}/visibility`,{previous_person:face.person_id,revision:face.revision,hidden:true},"PUT"))}>{tr("Kein Gesicht – ausblenden")}</button></>}</div>)}</div>
      {data.faces.some(face=>face.hidden)&&<details><summary>{tr("Ausgeblendete Treffer")}</summary>{data.faces.filter(face=>face.hidden).map(face=><div key={face.id}><FaceCover file={photo.id} box={face.box}/>{writable&&<button disabled={busy} onClick={()=>void action(()=>api(`/photos/discover/faces/${face.id}/visibility`,{previous_person:face.person_id,revision:face.revision,hidden:false},"PUT"))}>{tr("Treffer wieder anzeigen")}</button>}</div>)}</details>}
      {!data.faces.some(face=>!face.hidden)&&<p>{tr("Keine Gesichter erkannt.")}</p>}
    </>}{error&&<p className="error" role="alert">{error}</p>}
    {editing&&<PersonEditor person={editing} workspace={photo.workspace_id} close={()=>setEditing(null)} changed={changed}/>}
  </section>;
}
