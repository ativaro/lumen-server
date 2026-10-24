import { useEffect, useRef, useState } from "react";
import { Compass, MapPin, ScanFace, Shapes, LoaderCircle } from "lucide-react";
import { api, states, type Task } from "./api";
import { tr } from "./i18n";
import { Empty } from "./ui";

export type Person = {can_write:boolean;id:string;name:string;revision:number;count:number;cover_id:string;box:number[]};
export type DiscoveryFilter = { year?:number; anniversary?:string; undated?:boolean; person?: string; category?: string; label: string };
type Category = {key:string;label:string;count:number;cover_id:string|null};
type Overview = {
  total:number;analyzed:number;ready:boolean;categories:Category[];
  automatic:{enabled:number;total:number;paused:boolean|null};
  analysis:{pending:number;queued:number;running:number;paused:number;cancelled:number;retry_waiting:number;failed:number;disabled:number;read_only:number};
  retry:{id:string;media_file:string;name:string;state:string;error:string;can_write:boolean}[];
  tasks:{id:string;state:string;error:string|null}[];
};
type People = {items:Person[];next_cursor:string|null};
export const personLabel = (p: {name:string;id?:string;person_id?:string}) => p.name || `${tr("Unbekannte Person")} · ${(p.person_id??p.id??"").slice(0,4)}`;

export function FaceCover({file,box}:{file:string;box:number[]}) {
  const [x,y,w,h]=box;
  return <span className="photos-face"><img src={`/api/photos/${file}/preview`} alt="" loading="lazy" style={{width:`${100/w}%`,height:`${100/h}%`,left:`${-100*x/w}%`,top:`${-100*y/h}%`}}/></span>;
}

export function PersonEditor({person,close,changed}:{person:Person;close:()=>void;changed:()=>void}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [name,setName]=useState(person.name),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [people,setPeople]=useState<People|null>(null),[target,setTarget]=useState("");
  useEffect(()=>{const previous=document.activeElement;dialog.current?.showModal();const c=new AbortController();api<People>(`/photos/discover/people?merge_from=${person.id}`,undefined,undefined,c.signal).then(setPeople).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>{c.abort();if(previous instanceof HTMLElement&&previous.isConnected)previous.focus();};},[]);
  async function save(merge=false) {
    setBusy(true);setError("");
    try {
      const next=people?.items.find(p=>p.id===target);
      if(merge && next) await api(`/photos/discover/people/${person.id}/merge`,{target,revision:person.revision,target_revision:next.revision});
      else await api(`/photos/discover/people/${person.id}`,{title:name,revision:person.revision},"PATCH");
      changed();close();
    } catch(e){setError((e as Error).message);} finally{setBusy(false);}
  }
  return <dialog ref={dialog} className="photos-dialog" onClose={close} onCancel={e=>{if(busy)e.preventDefault();}} aria-labelledby="person-editor-title"><form onSubmit={e=>{e.preventDefault();void save();}}>
    <h2 id="person-editor-title">{tr("Person benennen")}</h2><FaceCover file={person.cover_id} box={person.box}/>
    <label>{tr("Name")}<input autoFocus required maxLength={200} value={name} onChange={e=>setName(e.target.value)}/></label>
    <p>{tr("Ähnliche Gesichter sind Vorschläge. Prüfe die Fotos, bevor du sie benennst oder zusammenführst.")}</p>
    <details><summary>{tr("Mit einer anderen Person zusammenführen")}</summary><label>{tr("Zielperson")}<select value={target} onChange={e=>setTarget(e.target.value)}><option value="">{tr("Person auswählen")}</option>{people?.items.filter(p=>p.id!==person.id).map(p=><option key={p.id} value={p.id}>{personLabel(p)} · {p.count} {tr(p.count===1?"Foto":"Fotos")}</option>)}</select></label>
      {people?.next_cursor&&<button type="button" disabled={busy} onClick={async()=>{setBusy(true);try{const next=await api<People>(`/photos/discover/people?merge_from=${person.id}&after=${people.next_cursor}`);setPeople(old=>old&&({...next,items:[...old.items,...next.items]}));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr("Weitere Personen laden")}</button>}
      <p>{tr("Alle zugeordneten Gesichter wechseln zur Zielperson. Einzelne falsche Zuordnungen kannst du in den Bilddetails wieder trennen.")}</p>
      <button type="button" disabled={busy||!target} onClick={()=>void save(true)}>{tr("Zusammenführen")}</button></details>
    {error&&<p role="alert" className="error">{error}</p>}<footer><button type="button" disabled={busy} onClick={close}>{tr("Abbrechen")}</button><button disabled={busy||!name.trim()} className="primary">{tr("Speichern")}</button></footer>
  </form></dialog>;
}

export default function PhotoDiscover({view,navigate,filter,openTask,revision,changed}:{view:"discover"|"people"|"motifs";navigate:(view:"discover"|"people"|"motifs"|"places")=>void;filter:(value:DiscoveryFilter)=>void;openTask:(task:Task)=>void;revision:number;changed:()=>void}) {
  const [data,setData]=useState<Overview|null>(null),[people,setPeople]=useState<People|null>(null),[error,setError]=useState(""),[busy,setBusy]=useState(false),[editing,setEditing]=useState<Person|null>(null);
  const [retrying,setRetrying]=useState<string|null>(null);
  const requests=useRef(new Map<string,string>());
  useEffect(()=>{
    const c=new AbortController();let pending=false;
    async function refresh(){if(pending||document.hidden)return;pending=true;try{const a=await api<Overview>(`/photos/discover`,undefined,undefined,c.signal);if(!c.signal.aborted)setData(a);}catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{pending=false;}}
    void refresh();const timer=window.setInterval(()=>void refresh(),3000);
    return()=>{c.abort();clearInterval(timer);};
  },[revision]);
  useEffect(()=>{const c=new AbortController();api<People>(`/photos/discover/people`,undefined,undefined,c.signal).then(p=>{if(!c.signal.aborted)setPeople(p);}).catch(e=>{if(!c.signal.aborted)setError((e as Error).message);});return()=>c.abort();},[revision,view,data?.analyzed]);
  async function retry(file:string){
    setRetrying(file);setError("");
    try{const request=requests.current.get(file)??crypto.randomUUID();requests.current.set(file,request);await api(`/photos/discover/analyze/${file}`,{request_id:request});requests.current.delete(file);}
    catch(e){setError((e as Error).message);}finally{setRetrying(null);changed();}
  }
  const peopleCards=(list:Person[])=><div className="photos-people">{list.map(p=><article key={p.id}><button className="photos-person" onClick={()=>filter({person:p.id,label:personLabel(p)})}><FaceCover file={p.cover_id} box={p.box}/><strong>{personLabel(p)}</strong><small>{p.count} {tr(p.count===1?"Foto":"Fotos")}</small></button>{p.can_write&&<button className="photos-person-edit" onClick={()=>setEditing(p)}>{tr(p.name?"Bearbeiten":"Benennen")}</button>}</article>)}</div>;
  const motifCards=(list:Category[])=><div className="photos-collections">{list.map(c=><button className="photos-album" key={c.key} onClick={()=>filter({category:c.key,label:tr(c.label)})}><span className="photos-tile"><Shapes size={30}/>{c.cover_id&&<img src={`/api/photos/${c.cover_id}/thumbnail`} alt="" loading="lazy" onError={e=>{e.currentTarget.hidden=true;}}/>}</span><strong>{tr(c.label)}</strong><small>{c.count} {tr(c.count===1?"Foto":"Fotos")}</small></button>)}</div>;
  return <div className="photos-discover">
    <nav className="photos-discover-tabs" aria-label={tr("Entdecken")}>
      {([["discover","Übersicht",Compass],["people","Personen",ScanFace],["places","Orte",MapPin],["motifs","Motive",Shapes]] as const).map(([key,label,Icon])=><button key={key} aria-current={view===key?"page":undefined} onClick={()=>navigate(key)}><Icon size={18}/>{tr(label)}</button>)}
    </nav>
    {!data&&!error&&<p role="status">{tr("Wird geladen …")}</p>}
    {data&&<>
      <div className="photos-analysis-bar"><div><strong>{data.analyzed} / {data.total} {tr("Fotos analysiert")}</strong><p>{tr("Die Erkennung läuft lokal auf deinem Server. Gesperrte Fotos bleiben ausgeschlossen.")}</p>
        <p role="status">{tr(data.automatic.paused===null?"Status des Hintergrunddienstes derzeit nicht verfügbar.":data.automatic.paused?"Die automatische Erkennung ist für Wartungsarbeiten pausiert.":!data.automatic.enabled?"Die automatische Erkennung ist für keine verfügbare Bibliothek aktiviert.":!data.ready?"Die automatische Erkennung wartet auf die lokalen Fotomodelle.":"Vorhandene und neue Fotos werden automatisch im Hintergrund erkannt. Du kannst Photos schließen.")}</p>
        {!data.automatic.enabled&&<p>{tr("Du kannst die automatische Erkennung in den Photos-Einstellungen deiner Bibliothek aktivieren.")}</p>}
        {(data.analysis.pending+data.analysis.queued+data.analysis.running)>0&&<p>{tr("Warten")}: {data.analysis.pending} · {tr("In Warteschlange")}: {data.analysis.queued} · {tr("In Arbeit")}: {data.analysis.running}</p>}
        {data.analysis.retry_waiting>0&&<p>{data.analysis.retry_waiting} {tr(data.analysis.retry_waiting===1?"Foto wartet auf einen erneuten Versuch.":"Fotos warten auf einen erneuten Versuch.")}</p>}
        {data.analysis.failed>0&&<p>{data.analysis.failed} {tr(data.analysis.failed===1?"Foto konnte nicht analysiert werden.":"Fotos konnten nicht analysiert werden.")} {tr("Du kannst einzelne Analysen unten erneut versuchen.")}</p>}
        {(data.analysis.paused+data.analysis.cancelled)>0&&<p>{tr("Pausiert")}: {data.analysis.paused} · {tr("Abgebrochen")}: {data.analysis.cancelled}. {tr("Diese Analysen starten nicht automatisch neu.")}</p>}
        {data.analysis.disabled>0&&<p>{data.analysis.disabled} {tr(data.analysis.disabled===1?"Foto liegt in einer Bibliothek mit ausgeschalteter automatischer Erkennung.":"Fotos liegen in Bibliotheken mit ausgeschalteter automatischer Erkennung.")}</p>}
        {data.analysis.read_only>0&&<p>{data.analysis.read_only} {tr(data.analysis.read_only===1?"Foto kann nur von Personen mit Bearbeitungsrecht analysiert werden.":"Fotos können nur von Personen mit Bearbeitungsrecht analysiert werden.")}</p>}
      </div></div>
      {!data.ready&&<p role="status">{tr("Die lokalen Fotomodelle sind auf diesem Server noch nicht eingerichtet.")}</p>}
      {data.retry.length>0&&<details className="photos-analysis-tasks"><summary>{tr("Analysen erneut versuchen")} ({data.retry.length})</summary>{data.retry.map(t=><p key={t.id}><span><strong>{t.name}</strong></span><button disabled={!data.ready||!t.can_write||retrying!==null} aria-label={`${t.name}: ${tr("Analyse erneut versuchen")}`} onClick={()=>void retry(t.media_file)}>{retrying===t.media_file&&<LoaderCircle size={17} className="spin"/>}{tr("Erneut versuchen")}</button> <button onClick={async()=>{try{openTask(await api<Task>(`/tasks/${t.id}`));}catch(e){setError((e as Error).message);}}}>{tr("Auftrag öffnen")}</button><span>{tr(states[t.state]??t.state)}{t.error?` · ${tr(t.error)}`:""}</span></p>)}</details>}
      {data.tasks.some(t=>["queued","running","failed","interrupted"].includes(t.state))&&<details className="photos-analysis-tasks"><summary>{tr("Analyseaufträge")}</summary>{data.tasks.filter(t=>["queued","running","failed","interrupted"].includes(t.state)).map(t=><p key={t.id}><button onClick={async()=>{try{openTask(await api<Task>(`/tasks/${t.id}`));}catch(e){setError((e as Error).message);}}}>{tr(states[t.state]??t.state)} · {tr("Auftrag öffnen")}</button>{t.error&&<span>{tr(t.error)}</span>}</p>)}</details>}
      {view!=="motifs"&&<section><header className="photos-discover-heading"><h3>{tr("Personen")}</h3>{view==="discover"&&<button onClick={()=>navigate("people")}>{tr("Alle Personen")}</button>}</header>
        {people&&!people.items.length?<Empty icon={ScanFace} title={tr("Noch keine Personen erkannt")} text={tr("Die lokale Erkennung sucht in deinen Fotos nach Gesichtern. Danach kannst du Personen benennen und falsche Zuordnungen korrigieren.")}/>:peopleCards((people?.items??[]).slice(0,view==="discover"?6:undefined))}
        {view==="people"&&people?.next_cursor&&<button disabled={busy} onClick={async()=>{setBusy(true);try{const next=await api<People>(`/photos/discover/people?after=${people.next_cursor}`);setPeople(old=>old&&({...next,items:[...old.items,...next.items]}));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr("Weitere Personen laden")}</button>}
      </section>}
      {view==="discover"&&<button className="photos-place-link" onClick={()=>navigate("places")}><MapPin size={28}/><span><strong>{tr("Orte")}</strong><small>{tr("Fotos auf der Karte entdecken")}</small></span><span aria-hidden="true">→</span></button>}
      {view!=="people"&&<section><header className="photos-discover-heading"><h3>{tr("Motive")}</h3>{view==="discover"&&<button onClick={()=>navigate("motifs")}>{tr("Alle Motive")}</button>}</header>{motifCards([...data.categories].sort((a,b)=>Number(b.count>0)-Number(a.count>0)).slice(0,view==="discover"?6:undefined))}</section>}
    </>}
    {error&&<p role="alert" className="error">{error}</p>}
    {editing&&<PersonEditor person={editing} close={()=>setEditing(null)} changed={changed}/>}
  </div>;
}
