import { useEffect, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";

type Labels={caption:string;rating:number;revision:number;updated:string|null};
export default function PhotoLabels({id,writable,project}:{id:string;writable:boolean;project?:boolean}) {
  const [data,setData]=useState<Labels|null>(null),[error,setError]=useState(""),[busy,setBusy]=useState(false),[saved,setSaved]=useState(false),[reload,setReload]=useState(0);
  useEffect(()=>{const c=new AbortController();api<Labels>(`/photos/${id}/labels`,undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted){setData(v);setError("");}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[id,reload]);
  async function save(){if(!data||busy)return;setBusy(true);setError("");try{setData(await api<Labels>(`/photos/${id}/labels`,{caption:data.caption,rating:data.rating,revision:data.revision},"PUT"));setSaved(true);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <form className="photo-labels" onSubmit={e=>{e.preventDefault();void save();}}><h3>{tr("Bildtext und Bewertung")}</h3>{project && <p>{tr("Sichtbar für Mitglieder dieses Projekts.")}</p>}
    {data&&<fieldset disabled={busy||!writable}><label>{tr("Bildtext")}<textarea maxLength={5000} rows={3} value={data.caption} onChange={e=>{setData({...data,caption:e.target.value});setSaved(false);}}/></label><label>{tr("Bewertung")}<select value={data.rating} onChange={e=>{setData({...data,rating:Number(e.target.value)});setSaved(false);}}>{[0,1,2,3,4,5].map(n=><option key={n} value={n}>{n?"★".repeat(n):tr("Keine Bewertung")}</option>)}</select></label>{writable&&<button type="submit">{tr("Speichern")}</button>}</fieldset>}
    {data?.updated&&<small>{tr("Geändert am")}: {new Date(data.updated).toLocaleString(locale())}</small>}{saved&&<p role="status">{tr("Gespeichert")}</p>}
    {error&&<><p role="alert" className="error">{error}</p><button type="button" onClick={()=>setReload(n=>n+1)}>{tr("Gespeicherten Stand laden")}</button></>}
  </form>;
}
