import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Boxes, Clock3, Code2, Info, Plus, Star, Upload, RefreshCw, Wrench, Workflow, X } from "lucide-react";
import { api, states, type Task } from "./api";
import { gone, lastRead } from "./read-requests";
import { locale, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import help from "./code-library-help.json";
import { TemplateReview } from "./code-library-template";
import { CodeEntry } from "./code-library-entry";
import {CodeProject,type CodeDraft,type CodeModels} from "./code-project";
import {BlockEditor,type BlockDraft} from "./code-block-editor";
import { ToolEditor } from "./code-tool-editor";
import {PublishedCodeApp} from "./code-app-use";
import { LivingAutomation } from "./code-living-automation";
import { NewCreation } from "./code-library-create";
import "./code-library.css";
import {CodeTrashAction} from "./code-management";
import {usePurge} from "./purge";
import {isDesktopPresentation} from "./app-routes";

export type Kind = "app" | "tool" | "automation" | "code";
export type CreationKind = "tool" | "routine" | "automation" | "code";
export type Entry = { id:string; kind:Kind; editor?:"routine"|null; title:string; description:string; definition:Record<string,string>; project_id:string|null; favorite:boolean; archived:boolean; revision:number; last_task:string|null; task_state?:string|null; has_content?:boolean; routine_enabled?:boolean|null;manual_blocks?:boolean;block_trigger_enabled?:boolean|null;block_state?:string|null;condition_zone?:string|null };
export type Project = {id:string;title:string};
export const names: Record<Kind,string> = {app:"Meine Apps",tool:"Werkzeuge",automation:"Automationen",code:"Code-Projekte"};
const creationLabels:Record<CreationKind,string>={tool:"Werkzeug erstellen",routine:"Routine erstellen",automation:"Automation erstellen",code:"Code-Projekt erstellen"};
const categories = [["tool","Werkzeuge",Wrench],["automation","Automationen",Workflow],["code","Code-Projekte",Code2]] as const;
type Category = typeof categories[number][0];
const blockStates:Record<string,string>={running:"Läuft",paused:"Pausiert",completed:"Abgeschlossen",failed:"Fehlgeschlagen",cancelled:"Abgebrochen",waiting_approval:"Wartet auf Erlaubnis"};
export const entryStatus = (item:Entry) => item.archived ? "Im Papierkorb" : item.block_trigger_enabled!=null ? tr(item.block_trigger_enabled?"Aktiv":"Pausiert")+(blockStates[item.block_state||""]?" · "+tr(blockStates[item.block_state||""]):"") : item.manual_blocks ? blockStates[item.block_state||""]||"Bereit" : item.last_task && !item.task_state ? "Auftrag nicht mehr verfügbar" : item.task_state ? states[item.task_state] || item.task_state : item.kind === "automation" ? item.routine_enabled ? "Aktiv" : "Pausiert" : item.has_content ? "Bereit" : "Entwurf";
export const isRoutine=(entry:Entry)=>entry.kind==="automation"&&(entry.editor==="routine"||entry.definition.editor==="routine");
const entryName=(entry:Entry)=>isRoutine(entry)?"Zeitpläne & Routinen":names[entry.kind];
export function Guide({kind}:{kind?:Kind|"routine"}) {
  return <details className="lc-help"><summary>{tr(kind ? "Was macht dieser Eintrag?" : "Was kann ich mit Lumen machen?")}</summary>
    <div>{help.filter(item=>kind?item.key===kind:item.key!=="app").map(item=><details className="lc-help-topic" key={item.key}><summary><strong>{tr(item.title)}</strong><small>{tr(item.subtitle)}</small></summary><p>{tr(item.body)}</p><p className="muted"><strong>{tr("Beispiel:")}</strong> {tr(item.example)}</p></details>)}</div>
  </details>;
}
export function CodeLibrary({initialId,initialRun,onSelect,onDirty,openTask,go,userId}:{userId?:string;initialId?:string;initialRun?:string;onSelect:(id:string|null)=>void;onDirty:(value:boolean)=>void;openTask:(task:Task)=>void;go:(page:string)=>void}) {
  const embedded=isDesktopPresentation();
  const [archived,setArchived]=useState(false),[published,setPublished]=useState(false);
  const [category,setCategory]=useState<Category>("automation"),[query,setQuery]=useState(""),[project,setProject]=useState("all"),[sort,setSort]=useState("recent");
  const [rows,setRows]=useState<Entry[]>([]),[projects,setProjects]=useState<Project[]>([]),[next,setNext]=useState<number|null>(null),[entry,setEntry]=useState<Entry|null>(null);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[loading,setLoading]=useState(true),[refresh,setRefresh]=useState(0),[creating,setCreating]=useState(false);
  const [selectedId,setSelectedId]=useState<string|null>(null);
  const clientReloading=useRef(false);
  const modelCache=useRef<Promise<CodeModels>|null>(null);
  const templateFile=useRef<HTMLInputElement>(null),list=useRef<HTMLDivElement>(null),preview=useRef<HTMLDialogElement>(null),blockDrafts=useRef(new Map<string,BlockDraft>()),codeDrafts=useRef(new Map<string,CodeDraft>()),dirtyReporter=useRef(onDirty);
  dirtyReporter.current=onDirty;
  const draftDirty=useCallback((value:boolean)=>onDirty(value||blockDrafts.current.size>0||codeDrafts.current.size>0),[onDirty]);
  useEffect(()=>{const warn=(event:BeforeUnloadEvent)=>{if(blockDrafts.current.size||!clientReloading.current&&codeDrafts.current.size){event.preventDefault();event.returnValue='';}};window.addEventListener('beforeunload',warn);return()=>{window.removeEventListener('beforeunload',warn);blockDrafts.current.clear();codeDrafts.current.clear();dirtyReporter.current(false);};},[]);
  const [details,setDetails]=useState(false),[editingTool,setEditingTool]=useState(false);
  const [imported,setImported]=useState<object|null>(null);
  const request=useRef<AbortController|null>(null),pending=useRef(false),creationIntent=useRef(''),heading=useRef<HTMLHeadingElement>(null);
  const wasDirty=useRef(false);
  const reportDirty=useCallback((value:boolean)=>{wasDirty.current=value;draftDirty(value);},[draftDirty]);
  const createKind=category;
  const params = new URLSearchParams({query,sort,kind:published&&category==="code"?"app":category,archived:String(archived)});
  if(category==="automation"&&!embedded)params.set("editor","automation");
  if(archived){params.delete("kind");params.delete("editor");}
  if(project!=="all")params.set("project_id",project);
  const filters=params.toString();
  useEffect(()=>{if(embedded)return;const controller=new AbortController();void (async()=>{
    try{const all:Project[]=[];let offset:number|null=0;while(offset!==null){const result:{items:Project[];next_offset:number|null}=await api("/project-collections?offset="+offset,undefined,undefined,controller.signal);all.push(...result.items);offset=result.next_offset;}if(!controller.signal.aborted)setProjects(all);}
    catch(e){if(!controller.signal.aborted)setError((e as Error).message);}
  })();return()=>controller.abort();},[]);
  useEffect(()=>{
    preview.current?.close();
    const controller=new AbortController();request.current=controller;
    const known=lastRead<{items:Entry[];next:number|null}>("/code-library?"+filters);
    setLoading(!known);setRows(known?.items??[]);setNext(known?.next??null);
    const timer=setTimeout(()=>{void api<{items:Entry[];next:number|null}>("/code-library?"+filters,undefined,undefined,controller.signal).then(result=>{
      if(!controller.signal.aborted){setRows(result.items);setNext(result.next);}
    }).catch(e=>{if(!controller.signal.aborted){if(gone(e)){setRows([]);setNext(null);}setError(e.message);}}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});},120);
    return()=>{clearTimeout(timer);controller.abort();};
  },[filters,refresh]);
  useEffect(()=>{
    const controller=new AbortController();setEntry(null);setDetails(false);setEditingTool(false);
    if(initialId)void api<Entry>("/code-library/"+initialId,undefined,undefined,controller.signal).then(value=>{if(!controller.signal.aborted){setEntry(value);setCategory(value.kind==="app"?"code":value.kind);setPublished(value.kind==="app");}}).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[initialId]);
  // The trash of this library also holds the Inbox rules: say so, on the page and for each one about to go.
  const [ruleIds,setRuleIds]=useState<string[]>([]);
  useEffect(()=>{setRuleIds([]);if(!archived)return;const controller=new AbortController();
    void api<{items:Entry[]}>("/code-library?archived=true&trigger=message,calendar",undefined,undefined,controller.signal).then(result=>{if(!controller.signal.aborted)setRuleIds(result.items.map(r=>r.id));}).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[archived,refresh]);
  const purge=usePurge("library",()=>setRefresh(v=>v+1),ids=>ids.some(id=>ruleIds.includes(id))&&<p>{tr("Darunter sind Regeln aus Inbox.")}</p>);
  useEffect(()=>{heading.current?.focus();},[entry?.id]);
  useEffect(()=>{setSelectedId(old=>rows.some(r=>r.id===old)?old:rows[0]?.id||null);},[rows]);
  const isBlocks=entry?.kind==="automation"&&entry.definition.flow&&[2,3].includes(JSON.parse(entry.definition.flow).version);
  const selected=rows.find(r=>r.id===selectedId)||null;
  const projectName=(id:string|null)=>projects.find(p=>p.id===id)?.title||(id?tr(embedded?"Zugeordnetes Projekt":"Projekt nicht mehr verfügbar"):tr("Ohne Projekt"));
  async function favorite(item:Entry){const full=await api<Entry>("/code-library/"+item.id);await api("/code-library/"+item.id,editBody(full,{favorite:!full.favorite}),"PUT");setRefresh(v=>v+1);}
  function moveSelection(event:React.KeyboardEvent){if(!(event.target as HTMLElement).closest('[data-select-entry]'))return;const index=rows.findIndex(r=>r.id===selectedId);let next=index;
    if(event.key==='ArrowDown')next=Math.min(rows.length-1,index+1);else if(event.key==='ArrowUp')next=Math.max(0,index-1);else if(event.key==='Home')next=0;else if(event.key==='End')next=rows.length-1;else if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='d'&&selected){event.preventDefault();void action(()=>favorite(selected));return;}else return;
    event.preventDefault();if(rows[next]){setSelectedId(rows[next].id);list.current?.querySelectorAll<HTMLButtonElement>('[data-select-entry]')[next]?.focus();}}
  async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError("");try{await fn();}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
  function back(){setEditingTool(false);setDetails(false);setEntry(null);onSelect(null);setRefresh(v=>v+1);}
  function switchCategory(key:Category){
    if(busy||((creating||entry)&&wasDirty.current&&!confirm(tr("Ungespeicherte Änderungen verwerfen?"))))return;
    creationIntent.current="";
    setCreating(false);setError("");setCategory(key);setArchived(false);setPublished(false);
    if(entry||initialId||creating)back();
  }
  const [creationGoal,setCreationGoal]=useState("");
  function switchToAutomation(goal=""){setCreationGoal(goal);setCategory("automation");setCreating(true);}
  const collectionTitle=<PageTitle eyebrow="LUMEN CODE & AUTOMATION" title={tr(archived?"Papierkorb":published?"Veröffentlichte Anwendungen":names[category])}><button className="primary" onClick={()=>{setCreationGoal("");setCreating(true);}} disabled={busy||!!entry}><Plus size={17}/>{tr(creationLabels[createKind])}</button></PageTitle>;
  const navigation=<><nav className="lc-categories" aria-label={tr("Sammlungsbereiche")}><span className="lc-rail-label">{tr("Sammlung")}</span>{categories.map(([key,label,Icon])=><button key={key} aria-current={category===key?"page":undefined} onClick={()=>switchCategory(key)}><Icon size={17}/>{tr(label)}</button>)}
    <button disabled={embedded} onClick={()=>go("settings")}>{tr("Eigene Dienste")} <ArrowRight size={14}/></button>
  </nav><select className="lc-category-select" aria-label={tr("Sammlungsbereiche")} value={creating||initialId?"":category} onChange={e=>{if(e.target.value==="settings")go(e.target.value);else switchCategory(e.target.value as Category);}}>{(creating||initialId)&&<option value="" disabled>{tr("Zur Sammlung")}</option>}{categories.map(([key,label])=><option key={key} value={key}>{tr(label)}</option>)}<option disabled={embedded} value="settings">{tr("Eigene Dienste")}</option></select></>;
  const writingAutomation=creating&&category==="automation";
  const livingEntry=entry&&isBlocks&&!isRoutine(entry)&&!entry.archived&&!initialRun&&JSON.parse(entry.definition.flow).version===3;
  return <section className="lc-page"><div className="lc-layout">{navigation}<div className="lc-main">
    {error&&<p className="error" role="alert">{error}</p>}
    {creating?(writingAutomation?<LivingAutomation initialPrompt={creationGoal} projects={projects} back={()=>switchCategory(category)} onDirty={reportDirty}/>:<NewCreation initialKind={createKind} projects={projects} close={()=>{creationIntent.current="";setCreating(false);}} onDirty={reportDirty} create={body=>{if(!creationIntent.current)creationIntent.current=crypto.randomUUID();void action(async()=>{const created=await api<Entry>("/code-library?operation_id="+creationIntent.current,body);creationIntent.current="";setCreating(false);onSelect(created.id);});}} busy={busy} openAutomation={switchToAutomation}/>):<>
    {entry&&!(entry.kind==="app"&&!entry.archived&&!details||editingTool||isBlocks||entry.kind==="code"&&!details&&!entry.archived)&&collectionTitle}
    {initialId&&!entry ? <p role="status">{tr("Eintrag wird geladen …")} <button onClick={back}>{tr("Zur Sammlung")}</button></p> : entry&&entry.kind==="code"&&!details&&!entry.archived ? <CodeProject modelCache={modelCache} key={entry.id} userId={userId} drafts={codeDrafts.current} prepareClientReload={()=>{if(blockDrafts.current.size)return false;clientReloading.current=true;return true;}} entry={entry} back={back} details={()=>setDetails(true)} openTask={openTask} onDirty={reportDirty} select={onSelect} create={()=>{back();setCategory("code");setCreating(true);}}/> : entry&&livingEntry ? <LivingAutomation key={entry.id} initial={entry} projects={projects} back={back} onDirty={reportDirty}/> : entry&&isBlocks ? <BlockEditor initialRun={initialRun} key={entry.id+':'+entry.revision} entry={entry} projects={projects} drafts={blockDrafts.current} back={back} saved={setEntry} onDirty={reportDirty}/> : entry&&editingTool ? <ToolEditor entry={entry} back={()=>setEditingTool(false)} saved={e=>{setEntry(e);setEditingTool(false);}} onDirty={reportDirty}/> : entry&&entry.kind==="app"&&!entry.archived&&!details ? <PublishedCodeApp key={entry.id} entry={entry} back={back} openCode={onSelect}/> : entry ? <><h2 tabIndex={-1} ref={heading} className="lc-entry-title">{entry.title}</h2><CodeEntry key={entry.id} editTool={()=>setEditingTool(true)} entry={entry} projects={projects} onSaved={value=>setEntry(current=>current?.id===value.id&&value.revision>=current.revision?value:current)} onDirty={reportDirty} back={back} openTask={openTask} go={go}/></> : <>
    <div className="lc-collection">
      {collectionTitle}<p className="lc-intro">{tr("Ein Werkzeug, eine Routine, eine Automation oder dein Code-Projekt.")}</p>
      <div className="lc-filters"><input aria-label={tr("Sammlung durchsuchen")} type="search" maxLength={200} placeholder={tr("Name oder Aufgabe suchen …")} value={query} onChange={e=>setQuery(e.target.value)}/>
        <select disabled={embedded} title={embedded?tr("Die Projektwahl ist in diesem Desktopfenster noch nicht verfügbar."):undefined} aria-label={tr("Nach Projekt filtern")} value={project} onChange={e=>setProject(e.target.value)}><option value="all">{tr("Alle Projekte")}</option><option value="">{tr("Ohne Projekt")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select>
        <select aria-label={tr("Sortieren")} value={sort} onChange={e=>setSort(e.target.value)}><option value="recent">{tr("Zuletzt verwendet")}</option><option value="name">{tr("Name A–Z")}</option><option value="kind">{tr("Nach Art")}</option></select></div>
      <div className="lc-collection-toolbar"><p className="muted lc-count" role="status">{loading?tr("Sammlung wird geladen …"):rows.length.toLocaleString(locale())+" "+tr(rows.length===1?"Eintrag":"Einträge")+(next!==null?" +":"")}</p><button className="secondary" disabled={busy||loading} onClick={()=>setRefresh(v=>v+1)}><RefreshCw size={16}/>{tr("Aktualisieren")}</button></div>
      {archived&&ruleIds.length>0&&<p className="muted">{tr("Im Papierkorb liegen auch Regeln aus Inbox. „Papierkorb leeren“ löscht sie mit.")}</p>}
      {archived&&(rows.length>0||ruleIds.length>0)&&<div className="lc-actions"><button className="secondary" disabled={busy||loading} onClick={()=>purge.ask({all:true})}>{tr("Papierkorb leeren")}</button></div>}{purge.dialog}
      <div className="lc-collection-content"><div>
      <div aria-busy={loading} ref={list} onKeyDown={moveSelection} role="list" aria-label={tr("Sammlungseinträge")}>{loading ? <p role="status">{tr("Sammlung wird geladen …")}</p> : !rows.length ? <div className="lc-empty"><Empty icon={Boxes} title={tr(query||project!=="all"?"Keine passenden Einträge":"Hier beginnt deine Sammlung")} text={tr(query||project!=="all"?"Versuche einen anderen Suchbegriff oder passe die Auswahl an.":"Ein Werkzeug, eine Routine, eine Automation oder dein Code-Projekt.")}/><button onClick={()=>{if(query||project!=="all"){setQuery("");setProject("all");}else {setCreationGoal("");setCreating(true);}}}>{tr(query||project!=="all"?"Filter zurücksetzen":"Neu erstellen")}</button></div> : rows.map(item=>{const Icon=isRoutine(item)?Clock3:{app:Boxes,tool:Wrench,automation:Workflow,code:Code2}[item.kind];return <div role="listitem" key={item.id} className={"lc-row"+(selectedId===item.id?" selected":"")}>
        <button data-select-entry className="lc-open" onFocus={()=>setSelectedId(item.id)} onClick={()=>onSelect(item.id)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();onSelect(item.id);}}}><span className="lc-kind"><Icon size={20}/></span><span className="lc-row-text"><strong>{item.title}</strong><small className="lc-row-description">{item.description||tr("Noch keine Beschreibung")}</small><span className="lc-row-meta"><small>{tr(entryName(item))}</small><small>{projectName(item.project_id)}</small><small>{tr(entryStatus(item))}</small></span></span></button>
        <div className="lc-row-actions"><button aria-label={tr(item.favorite?"Favorit entfernen":"Als Favorit")+": "+item.title} aria-pressed={item.favorite} disabled={busy} onClick={()=>void action(()=>favorite(item))}><Star size={17} fill={item.favorite?"currentColor":"none"}/></button>
        <button aria-label={tr("Beschreibung anzeigen")+": "+item.title} onClick={()=>{setSelectedId(item.id);requestAnimationFrame(()=>preview.current?.showModal());}}><Info size={17}/></button>
        <CodeTrashAction entry={item} changed={()=>setRefresh(v=>v+1)}/>{archived&&<button aria-label={tr("Endgültig löschen")+": "+item.title} disabled={busy} onClick={()=>purge.ask({ids:[item.id]})}><X size={17}/></button>}<button className="lc-row-open" aria-label={tr("Öffnen")+": "+item.title} onClick={()=>onSelect(item.id)}>{tr("Öffnen")}<ArrowRight size={16}/></button></div>
      </div>;})}</div></div>
      </div>
      {selected&&<dialog ref={preview} className="lc-dialog lc-selection" aria-labelledby="lc-selection-title"><header><small>{tr(entryName(selected))}</small><button aria-label={tr("Schließen")} onClick={()=>preview.current?.close()}><X size={17}/></button></header><h2 id="lc-selection-title">{selected.title}</h2><p>{selected.description||tr("Noch keine Beschreibung")}</p><dl><dt>{tr("Projekt")}</dt><dd>{projectName(selected.project_id)}</dd><dt>{tr("Status")}</dt><dd>{tr(entryStatus(selected))}</dd></dl><div className="lc-actions"><button className="primary" onClick={()=>{preview.current?.close();onSelect(selected.id);}}>{tr("Öffnen")} <ArrowRight size={16}/></button><button disabled={busy} aria-pressed={selected.favorite} onClick={()=>void action(()=>favorite(selected))}><Star size={16} fill={selected.favorite?"currentColor":"none"}/>{tr(selected.favorite?"Favorit entfernen":"Als Favorit")}</button><CodeTrashAction key={selected.id} entry={selected} changed={()=>{preview.current?.close();setRefresh(v=>v+1);}}/></div></dialog>}
      <div className="lc-actions lc-collection-actions">{next!==null&&<button disabled={busy||loading} onClick={()=>void action(async()=>{const controller=request.current;if(!controller||controller.signal.aborted)return;const result=await api<{items:Entry[];next:number|null}>("/code-library?"+filters+"&offset="+next,undefined,undefined,controller.signal);if(!controller.signal.aborted){setRows(old=>[...old,...result.items]);setNext(result.next);}})}>{tr("Weitere laden")}</button>}
      <button disabled={busy} onClick={()=>templateFile.current?.click()}><Upload size={16}/>{tr("Vorlage importieren")}</button><input hidden ref={templateFile} aria-label={tr("Vorlage auswählen")} type="file" accept=".json" disabled={busy} onChange={e=>{const file=e.target.files?.[0];e.target.value="";if(file)void action(async()=>{if(file.size>2000000)throw new Error(tr("Vorlage ist zu groß."));const template=JSON.parse(await file.text());if(!template||typeof template!=="object"||Array.isArray(template))throw new Error(tr("Ungültige Lumen-Vorlage."));setImported(template);});}}/>
      </div><details className="lc-archive-filter"><summary>{tr("Anzeigeoptionen")}</summary><label><input type="checkbox" checked={archived} onChange={e=>setArchived(e.target.checked)}/>{tr("Papierkorb anzeigen")}</label>{category==="code"&&!archived&&<label><input type="checkbox" checked={published} onChange={e=>setPublished(e.target.checked)}/>{tr("Veröffentlichte Anwendungen")}</label>}</details><Guide/>
    </div></>}</>}
    {imported&&<TemplateReview value={imported} close={()=>setImported(null)} busy={busy} label={tr("Als eigenen Entwurf übernehmen")} confirm={()=>void action(async()=>{const created=await api<Entry>("/code-library/import",imported);setImported(null);onSelect(created.id);})}/>}
    </div></div></section>;
}
export function editBody(entry:Entry,changes:Partial<Entry>={}){const {kind,title,description,definition,project_id,revision,favorite,archived}={...entry,...changes};return{kind,title,description,definition,project_id,revision,favorite,archived};}
