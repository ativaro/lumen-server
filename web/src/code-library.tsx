import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Boxes, Code2, Plus, Star } from "lucide-react";
import { api, states, type Task } from "./api";
import { tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import help from "./code-library-help.json";
import { TemplateReview } from "./code-library-template";
import { CodeEntry } from "./code-library-entry";
import "./code-library.css";

export type Kind = "app" | "tool" | "automation" | "code";
export type Entry = { id:string; kind:Kind; title:string; description:string; definition:Record<string,string>; project_id:string|null; favorite:boolean; archived:boolean; revision:number; last_task:string|null; task_state?:string|null; has_content?:boolean; routine_enabled?:boolean|null };
export type Project = {id:string;title:string};
export const names: Record<Kind,string> = {app:"Kleine Apps",tool:"Werkzeuge",automation:"Automationen",code:"Code-Projekte"};
export const entryStatus = (item:Entry) => item.archived ? "Archiviert" : item.last_task && !item.task_state ? "Auftrag nicht mehr verfügbar" : item.task_state ? states[item.task_state] || item.task_state : item.kind === "automation" ? item.routine_enabled ? "Aktiv" : "Pausiert" : item.has_content ? "Bereit" : "Entwurf";
export function Guide({kind}:{kind?:Kind}) {
  return <details className="lc-help"><summary>{tr(kind ? "Was macht dieser Eintrag?" : "Was kann ich mit Lumen machen?")}</summary>
    <div>{help.filter(item=>!kind || item.key===kind).map(item=><details className="lc-help-topic" key={item.key}><summary><strong>{tr(item.title)}</strong><small>{tr(item.subtitle)}</small></summary><p>{tr(item.body)}</p><p className="muted"><strong>{tr("Beispiel:")}</strong> {tr(item.example)}</p></details>)}</div>
  </details>;
}
export function CodeLibrary({initialId,onSelect,onDirty,openTask,go}:{initialId?:string;onSelect:(id:string|null)=>void;onDirty:(value:boolean)=>void;openTask:(task:Task)=>void;go:(page:string)=>void}) {
  const [category,setCategory]=useState("all"),[query,setQuery]=useState(""),[project,setProject]=useState("all"),[sort,setSort]=useState("recent");
  const [rows,setRows]=useState<Entry[]>([]),[projects,setProjects]=useState<Project[]>([]),[next,setNext]=useState<number|null>(null),[entry,setEntry]=useState<Entry|null>(null);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[loading,setLoading]=useState(true),[refresh,setRefresh]=useState(0),[creating,setCreating]=useState(false);
  const [imported,setImported]=useState<object|null>(null);
  const request=useRef<AbortController|null>(null),pending=useRef(false),heading=useRef<HTMLHeadingElement>(null);
  const params = new URLSearchParams({query,sort,archived:String(category==="archive"),favorite:String(category==="favorites"),attention:String(category==="attention")});
  if(Object.keys(names).includes(category))params.set("kind",category);
  if(project!=="all")params.set("project_id",project);
  const filters=params.toString();
  useEffect(()=>{const controller=new AbortController();void (async()=>{
    try{const all:Project[]=[];let offset:number|null=0;while(offset!==null){const result:{items:Project[];next_offset:number|null}=await api("/project-collections?offset="+offset,undefined,undefined,controller.signal);all.push(...result.items);offset=result.next_offset;}if(!controller.signal.aborted)setProjects(all);}
    catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
  })();return()=>controller.abort();},[]);
  useEffect(()=>{
    const controller=new AbortController();request.current=controller;setLoading(true);setRows([]);setNext(null);
    const timer=setTimeout(()=>{void api<{items:Entry[];next:number|null}>("/code-library?"+filters,undefined,undefined,controller.signal).then(result=>{
      if(!controller.signal.aborted){setRows(result.items);setNext(result.next);}
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message);}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});},120);
    return()=>{clearTimeout(timer);controller.abort();};
  },[filters,refresh]);
  useEffect(()=>{
    const controller=new AbortController();setEntry(null);
    if(initialId)void api<Entry>("/code-library/"+initialId,undefined,undefined,controller.signal).then(value=>{if(!controller.signal.aborted)setEntry(value);}).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[initialId]);
  useEffect(()=>{heading.current?.focus();},[entry?.id]);
  async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError("");try{await fn();}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
  function back(){setEntry(null);onSelect(null);setRefresh(v=>v+1);}
  return <section className="lc-page">
    <PageTitle eyebrow="LUMEN CODE & AUTOMATION" title={tr("Meine Sammlung")}><button onClick={()=>setCreating(true)} disabled={busy||!!entry}><Plus size={17}/>{tr("Neu erstellen")}</button></PageTitle>
    {error&&<p className="error" role="alert">{error}</p>}
    {initialId&&!entry ? <p role="status">{tr("Eintrag wird geladen …")} <button onClick={back}>{tr("Zur Sammlung")}</button></p> : entry ? <><h2 tabIndex={-1} ref={heading} className="lc-entry-title">{entry.title}</h2><CodeEntry key={entry.id} entry={entry} projects={projects} onDirty={onDirty} back={back} openTask={openTask} go={go}/></> : <>
    <p className="lc-intro">{tr("Apps mit eigener Oberfläche, Werkzeuge für einzelne Aufträge und Automationen für wiederkehrende Abläufe.")}</p>
    <div className="lc-layout"><nav className="lc-categories" aria-label={tr("Sammlungsbereiche")}>{[["all","Alle Einträge"],["favorites","Favoriten"],...Object.entries(names),["attention","Braucht dich"],["archive","Archiv"]].map(([key,label])=><button key={key} aria-current={category===key?"page":undefined} onClick={()=>setCategory(key)}>{tr(label)}</button>)}
      <button onClick={()=>go("projects")}>{tr("Projekt im Blick")} <ArrowRight size={14}/></button><button onClick={()=>go("settings")}>{tr("Eigene Dienste")} <ArrowRight size={14}/></button>
    </nav><div className="lc-collection">
      <div className="lc-filters"><input aria-label={tr("Sammlung durchsuchen")} type="search" maxLength={200} placeholder={tr("Name oder Aufgabe suchen …")} value={query} onChange={e=>setQuery(e.target.value)}/>
        <select aria-label={tr("Nach Projekt filtern")} value={project} onChange={e=>setProject(e.target.value)}><option value="all">{tr("Alle Projekte")}</option><option value="">{tr("Ohne Projekt")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select>
        <select aria-label={tr("Sortieren")} value={sort} onChange={e=>setSort(e.target.value)}><option value="recent">{tr("Zuletzt verwendet")}</option><option value="name">{tr("Name A–Z")}</option><option value="kind">{tr("Nach Art")}</option></select></div>
      <Guide/>
      <div aria-busy={loading}>{loading ? <p role="status">{tr("Sammlung wird geladen …")}</p> : !rows.length ? <Empty icon={Boxes} title={tr("Keine Einträge")} text={tr("Erstelle einen neuen Eintrag oder ändere die Filter.")}/> : rows.map(item=><div key={item.id} className="lc-row">
        <button className="lc-open" onClick={()=>{setError("");onSelect(item.id);}}><span className="lc-kind"><Code2 size={20}/><small>{tr(names[item.kind])}</small></span><span className="lc-row-text"><strong>{item.title}</strong><small>{item.description||tr("Noch keine Beschreibung")}</small></span><span className="lc-row-meta"><small>{tr(entryStatus(item))}</small><small>{projects.find(p=>p.id===item.project_id)?.title||(item.project_id?tr("Projekt nicht mehr verfügbar"):tr("Ohne Projekt"))}</small></span></button>
        <button aria-label={tr(item.favorite?"Favorit entfernen":"Als Favorit")+": "+item.title} aria-pressed={item.favorite} disabled={busy} onClick={()=>void action(async()=>{const full=await api<Entry>("/code-library/"+item.id);await api("/code-library/"+item.id,editBody(full,{favorite:!full.favorite}),"PUT");setRefresh(v=>v+1);})}><Star size={17} fill={item.favorite?"currentColor":"none"}/></button>
      </div>)}</div>
      <div className="lc-actions">{next!==null&&<button disabled={busy||loading} onClick={()=>void action(async()=>{const controller=request.current;if(!controller||controller.signal.aborted)return;const result=await api<{items:Entry[];next:number|null}>("/code-library?"+filters+"&offset="+next,undefined,undefined,controller.signal);if(!controller.signal.aborted){setRows(old=>[...old,...result.items]);setNext(result.next);}})}>{tr("Weitere laden")}</button>}
      <label className="lc-import">{tr("Vorlage importieren")}<input type="file" accept=".json" disabled={busy} onChange={e=>{const file=e.target.files?.[0];e.target.value="";if(file)void action(async()=>{if(file.size>2000000)throw new Error(tr("Vorlage ist zu groß."));const template=JSON.parse(await file.text());if(!template||typeof template!=="object"||Array.isArray(template))throw new Error(tr("Ungültige Lumen-Vorlage."));setImported(template);});}}/></label>
      <button onClick={()=>setRefresh(v=>v+1)}>{tr("Aktualisieren")}</button></div>
    </div></div></>}
    {imported&&<TemplateReview value={imported} close={()=>setImported(null)} busy={busy} label={tr("Als eigenen Entwurf übernehmen")} confirm={()=>void action(async()=>{const created=await api<Entry>("/code-library/import",imported);setImported(null);onSelect(created.id);})}/>}
    {creating&&<NewEntry close={()=>setCreating(false)} create={body=>void action(async()=>{const created=await api<Entry>("/code-library",body);setCreating(false);onSelect(created.id);})} busy={busy}/ >}
  </section>;
}
export function editBody(entry:Entry,changes:Partial<Entry>={}){const {kind,title,description,definition,project_id,revision,favorite,archived}={...entry,...changes};return{kind,title,description,definition,project_id,revision,favorite,archived};}
function NewEntry({close,create,busy}:{close:()=>void;create:(body:object)=>void;busy:boolean}){
  const dialog=useRef<HTMLDialogElement>(null);useEffect(()=>{dialog.current?.showModal();},[]);
  return <dialog ref={dialog} className="lc-dialog" onCancel={e=>{e.preventDefault();if(!busy)close();}}><form onSubmit={e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.currentTarget));create({...data,definition:{}});}}><h2>{tr("Neuer Eintrag")}</h2><fieldset disabled={busy}><label>{tr("Art")}<select name="kind">{Object.entries(names).map(([key,name])=><option key={key} value={key}>{tr(name)}</option>)}</select></label><label>{tr("Name")}<input autoFocus name="title" required maxLength={160}/></label><div className="lc-actions"><button type="button" onClick={close}><ArrowLeft size={16}/>{tr("Abbrechen")}</button><button className="primary">{tr("Erstellen")}</button></div></fieldset></form></dialog>;
}
