import {useEffect,useState} from "react";
import {api} from "./api";
import {tr} from "./i18n";
import type {DiscoveryFilter} from "./photo-discover";
type Timeline={today:string;timezone:string;years:{year:number;count:number;cover_id:string}[];next_cursor:number|null;undated:number;memory:{count:number;cover_id:string|null}};
export default function PhotoTimeline({workspace,filter}:{workspace:string;filter:(f:DiscoveryFilter)=>void}) {
  const [data,setData]=useState<Timeline|null>(null),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone;
  useEffect(()=>{const c=new AbortController();api<Timeline>(`/photos/timeline?workspace=${workspace}&timezone=${encodeURIComponent(timezone)}`,undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted)setData(r);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[workspace,timezone]);
  return <section className="photos-discover"><p>{tr("Nach dem Aufnahmedatum im Bild. Fehlt es, bleibt das Foto unter Ohne Aufnahmedatum. Rückblicke richten sich nach deiner Zeitzone.")}</p>
    {data&&<><h3>{tr("An diesem Tag")}</h3>{data.memory.count?<button className="photos-album" onClick={()=>filter({anniversary:data.today,label:tr("An diesem Tag")})}><span className="photos-tile"><img src={`/api/photos/${data.memory.cover_id}/thumbnail`} alt=""/></span><strong>{data.memory.count} {tr("Fotos aus früheren Jahren")}</strong></button>:<p>{tr("Für heute gibt es noch keine Rückblicke.")}</p>}
    <h3>{tr("Deine Jahre")}</h3><div className="photos-collections">{data.years.map(y=><button key={y.year} className="photos-album" onClick={()=>filter({year:y.year,label:String(y.year)})}><span className="photos-tile"><img src={`/api/photos/${y.cover_id}/thumbnail`} alt="" loading="lazy"/></span><strong>{y.year}</strong><small>{y.count} {tr("Fotos")}</small></button>)}</div>
    {!!data.undated&&<button onClick={()=>filter({undated:true,label:tr("Ohne Aufnahmedatum")})}>{tr("Ohne Aufnahmedatum")} ({data.undated})</button>}
    {data.next_cursor&&<button disabled={busy} onClick={()=>{setBusy(true);api<Timeline>(`/photos/timeline?workspace=${workspace}&timezone=${encodeURIComponent(timezone)}&after=${data.next_cursor}`).then(r=>setData(d=>d&&({...r,years:[...d.years,...r.years]}))).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>{tr("Weitere Jahre laden")}</button>}</>}
    {error&&<p role="alert" className="error">{error}</p>}
  </section>;
}
