import {useEffect} from "react";
import { ArrowUp, FileText, Link, MessageSquare, X } from "lucide-react";
import {states} from "./api";
import { tr, locale } from "./i18n";
import type { Project, ProjectReference, ResourceKind } from "./project-collections";
import {isDesktopPresentation} from "./app-routes";
import {ProjectTasks} from './project-tasks';
import {ProjectAttention} from './project-watch';

export type JournalView = "journal" | "material" | "conversations" | "results" | "tasks" | "watch";
const labels: Record<ResourceKind,string> = {file:"Datei",note:"Notiz",conversation:"Gespräch",task:"Auftrag",project_task:"Geplante Aufgabe",folder:"Drive-Ordner",url:"Weblink"};
const tabs: [JournalView,string][] = [["journal","Projektjournal"],["material","Quellen"],["conversations","Gespräche"],["results","Analysen & Recherchen"],["tasks","Aufgaben"],["watch","Mitdenken"]];
export const resultKinds = ["analysis","research","summary","photo_analyze"];
export const assignable: Record<JournalView, ResourceKind[]> = {
  journal: ["file","note","conversation","task","project_task","folder","url"], material: ["file","note","folder","url"],
  conversations: ["conversation"], results: ["project_task","task"], tasks: [], watch: [],
};
const analysis = (r:ProjectReference) => r.available && ["task","project_task","conversation"].includes(r.kind) && resultKinds.includes(r.resource?.kind || "");
const stamp = (value?:string) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString(locale(),{dateStyle:"medium",timeStyle:"short"}) : "";

export function ProjectJournal({project,links,hasMore,busy,editable,question,setQuestion,view,setView,ask,edit,archive,pick,open,unlink,more,initialTask,onTasksDirty,tasksChanged,members,startAnalysis,openExternal,createdTask}: {
  project:Project;links:ProjectReference[];hasMore:boolean;busy:boolean;editable:boolean;
  question:string;setQuestion:(value:string)=>void;ask:(text?:string)=>void;edit:()=>void;archive:()=>void;
  view:JournalView;setView:(value:JournalView)=>void;
  pick:(kind?:ResourceKind)=>void;open:(ref:ProjectReference)=>void;unlink:(ref:ProjectReference)=>void;more:()=>void;
  createdTask:(id:string)=>void;initialTask?:string;onTasksDirty:(value:boolean)=>void;tasksChanged:()=>void;
  openExternal?:(kind:"inbox"|"calendar"|"inbox_task",id:string)=>void;
  members:()=>void;startAnalysis:(purpose:"analysis"|"research")=>void;
}) {
  const embedded=isDesktopPresentation();
  useEffect(()=>{const params=new URLSearchParams(location.search);if(params.has("watch_proposal")||params.has('watch'))setView("watch")},[project.id]);
  const available=links.filter(r=>r.available);
  const tasks=available.filter(r=>r.kind==='project_task'&&r.resource?.kind==='manual');
  const pending=tasks.filter(r=>!r.resource?.done&&!r.resource?.archived);
  const shown=links.filter(r=>view==="journal" || view==="material"&&(["file","note","folder","url"].includes(r.kind)||analysis(r)&&r.resource?.state==="completed") || view==="conversations"&&r.kind==="conversation" || view==="results"&&analysis(r) || view==="tasks"&&["task","project_task"].includes(r.kind));
  function entry(ref:ProjectReference,timeline=false) {
    const type=ref.resource?.kind==="manual"?"Aufgabe":ref.resource?.kind==="research"?"Recherche":analysis(ref)?"Analyse":labels[ref.kind];
    return <div className={timeline?"lpj-entry":"lpc-reference"} key={ref.kind+ref.resource_id}>
      {timeline&&<time dateTime={ref.created}>{stamp(ref.created)}</time>}
      <div className={timeline?"lpj-entry-body":"lpj-resource-body"}>
        {timeline&&<small className="lpj-eyebrow">{tr(type)} · {tr("Zugeordnet")}</small>}
        {ref.kind==="url"&&ref.available&&/^https?:\/\//.test(ref.resource?.url||"")?<a className="lp-resource" href={ref.resource!.url} target="_blank" rel="noopener noreferrer"><span><strong>{ref.resource!.title}</strong><small>{tr("Weblink · Inhalt nicht automatisch gelesen")}</small></span></a>:<button className="lp-resource" disabled={!ref.available||busy||embedded&&!["project_task","conversation"].includes(ref.kind)} title={embedded&&!["project_task","conversation"].includes(ref.kind)?tr("Das Öffnen dieses Inhalts ist in diesem Desktopfenster noch nicht verfügbar."):undefined} onClick={()=>open(ref)}><span><strong>{ref.resource?.title||tr("Inhalt nicht mehr verfügbar")}</strong><small>{ref.available ? [tr(type), ref.resource?.done?tr("Erledigt"):ref.resource?.state?tr(states[ref.resource.state]||ref.resource.state):""].filter(Boolean).join(" · "):tr("Quelle fehlt oder Zugriff wurde entzogen")}</small></span></button>}
        {editable&&<button className="lpj-unlink" disabled={busy} aria-label={tr("Zuordnung entfernen")} title={tr("Nur diese Zuordnung entfernen; Original behalten")} onClick={()=>unlink(ref)}><X size={14}/></button>}
      </div>
    </div>;
  }
  return <>
    <header className="lpc-heading"><div><small className="lpj-eyebrow">{tr("LUMEN PROJEKTE")}</small><h1>{project.title}</h1></div>{project.role!=="reader"&&<div className="lpj-project-actions">{project.role==='manager'&&<button disabled={busy} onClick={members}>{tr('Projektmitglieder')}</button>}<button disabled={busy||project.archived} onClick={edit}>{tr("Bearbeiten")}</button><button disabled={busy||!!question.trim()} onClick={archive}>{tr(project.archived?"Wiederherstellen":"In den Papierkorb")}</button></div>}</header>
    {project.archived&&<p className="muted">{tr("Im Papierkorb – Originalinhalte bleiben erhalten.")}</p>}
    <nav className="lpj-tabs" aria-label={tr("Projektansichten")}>{tabs.filter(([key])=>key!=='watch'||!embedded).map(([key,title])=><button key={key} aria-current={view===key?"page":undefined} onClick={()=>setView(key)}>{tr(title)}</button>)}</nav>
    {view==='watch'&&!embedded?<ProjectAttention plan={text=>ask(text)} projectId={project.id} disabled={!editable} onDirty={onTasksDirty}
      createdTask={createdTask} openExternal={openExternal} openFile={id=>open({kind:'file',resource_id:id,available:true,resource:{id,title:''}})}
      openNote={id=>open({kind:'note',resource_id:id,available:true,resource:{id,title:''}})}
      openProjectTask={id=>open({kind:'project_task',resource_id:id,available:true,resource:{id,title:'',kind:'manual'}})}/>:view==='tasks'?<ProjectTasks project={project} initialTask={initialTask} onDirty={onTasksDirty} changed={tasksChanged}/>:<div className="lpj-layout">
      <section className="lpj-main" aria-label={tr("Projektverlauf")}>
        {view==="journal"&&<div className="lpj-overview"><small className="lpj-eyebrow">{tr("PROJEKTSTAND")}{project.updated?" · "+stamp(project.updated):""}</small>
          <h3>{tr(project.notes?"Was wir festgehalten haben":"Ein Ort für alles, was dazugehört.")}</h3>
          <p className="lp-notes">{project.notes||tr("Füge Quellen, Gespräche und Aufgaben hinzu. Hier bleiben ihre Zusammenhänge sichtbar.")}</p>
          <div className="lpj-counts"><span>{links.length}{hasMore?"+":""} {tr("zugeordnete Inhalte")}</span><span>{tasks.length} {tr("geladene Aufgaben")}</span><span>{available.filter(analysis).length} {tr("Analysen & Recherchen")}</span></div>
        </div>}
        <div className="lpj-section-heading"><h3>{tr(view==="journal"?"Zugeordnete Inhalte":tabs.find(([key])=>key===view)![1])}</h3>{editable&&<button disabled={busy} onClick={()=>pick(view==="material"?"file":view==="conversations"?"conversation":view==="results"?"project_task":undefined)}><Link size={15}/>{tr("Inhalt zuordnen")}</button>}</div>
        {view==="results"&&<><p className="muted">{tr("Recherchiere ein Thema oder vergleiche Projektquellen. Ergebnisse bleiben hier und werden als Projektquelle nutzbar.")}</p>{editable&&<div className="lpj-result-actions"><button className="primary" disabled={busy} onClick={()=>startAnalysis('research')}>{tr('Recherche starten')}</button><button disabled={busy} onClick={()=>startAnalysis('analysis')}>{tr('Quellen analysieren oder vergleichen')}</button></div>}</>}
        {shown.slice().sort((a,b)=>(b.created||"").localeCompare(a.created||"")).map(ref=>entry(ref,view==="journal"))}
        {!shown.length&&<p className="muted">{tr("Noch nichts zugeordnet.")}</p>}
        {hasMore&&<button disabled={busy} onClick={more}>{tr("Weitere Inhalte")}</button>}
      </section>
      <aside className="lpj-aside" aria-label={tr("Weiterdenken mit Lumen")}>
        <h3>{tr("Weiterdenken mit Lumen")}</h3><p>{tr(editable?"Stelle Fragen zu diesem Projekt. Lumen nutzt seine freigegebenen Quellen; das Gespräch bleibt dem Projekt zugeordnet.":"Stelle Fragen zu diesem Projekt. Lumen nutzt seine freigegebenen Quellen. Ohne Bearbeitungsrecht bleibt das Gespräch privat und wird hier nicht zugeordnet.")}</p>
        <form className="lpj-composer" onSubmit={e=>{e.preventDefault();ask();}}><label className="sr-only" htmlFor="project-question">{tr("Frage zum Projekt")}</label><textarea id="project-question" value={question} maxLength={12000} rows={4} disabled={busy} onChange={e=>setQuestion(e.target.value)} onKeyDown={e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();if(!busy&&question.trim())ask();}}} placeholder={tr("Was möchtest du über dein Projekt wissen?")}/><button disabled={busy||!question.trim()} type="submit"><ArrowUp size={15}/>{tr(busy?"Frage wird gesendet …":"Frage senden")}</button></form>
        {embedded&&<p className="muted">{tr("Verknüpfte Inhalte bleiben erhalten. Das Öffnen anderer Lumen-Apps ist in diesem Desktopfenster noch nicht verfügbar.")}</p>}<div className="lpj-integrations"><h3>{tr("Aus Lumen hinzufügen")}</h3><p>{tr("Originale und ihre Freigaben bleiben erhalten.")}</p>{editable&&<>{assignable[view].includes("file")&&<button disabled={busy} onClick={()=>pick("file")}><FileText size={16}/>{tr("Lumen Drive · Dateien")}</button>}{assignable[view].includes("note")&&<button disabled={busy} onClick={()=>pick("note")}><FileText size={16}/>{tr("Lumen Notes · Notizen")}</button>}{assignable[view].includes("conversation")&&<button disabled={busy} onClick={()=>pick("conversation")}><MessageSquare size={16}/>{tr("Lumen · Gespräche")}</button>}</>}</div>
        <div className="lpj-next"><h3>{tr("Offene Aufgaben")}</h3>{pending.slice(0,5).map(ref=><button className="lp-resource" disabled={busy} key={ref.kind+ref.resource_id} onClick={()=>open(ref)}>{ref.resource?.title}</button>)}{!pending.length&&<p>{tr(hasMore?"Weitere Inhalte laden, um zusätzliche Aufgaben zu sehen.":"Noch keine offenen Aufgaben.")}</p>}<button onClick={()=>setView("tasks")}>{tr("Alle Aufgaben ansehen")}</button></div>
      </aside>
    </div>}
  </>;
}
