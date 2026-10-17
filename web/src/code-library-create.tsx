import { useEffect, useState } from "react";
import { ArrowLeft, ArrowRight, Code2, PanelsTopLeft, WandSparkles, Workflow } from "lucide-react";
import { tr,locale } from "./i18n";
import type { Kind, Project } from "./code-library";
import {FlowEditor,FlowSummary,newFlow,flowPrompt,flowError,type Flow} from "./code-flow-editor";
import {BlockBuilder,newBlocks,type Blocks} from "./code-block-editor";
import ideas from "./code-creation-ideas.json";

const choices={app:{title:"Kleine App",text:"Eine eigene Oberfläche mit Eingaben und Ergebnissen.",icon:PanelsTopLeft},tool:{title:"Werkzeug",text:"Einen Auftrag mit neuen Eingaben wiederverwenden.",icon:WandSparkles},automation:{title:"Automation",text:"Einen Auslöser mit Aktionen verbinden.",icon:Workflow},code:{title:"Code im Projekt",text:"Im Chat entwickeln und Änderungen daneben prüfen.",icon:Code2}};
type Draft={title:string;prompt:string;project_id:string;idea:string;flow:Flow;blocks:Blocks;mode:string};
const blank=():Draft=>({title:"",prompt:"",project_id:"",idea:"",flow:newFlow(),blocks:newBlocks(),mode:"blocks"});
export function NewCreation({projects,close,create,busy,onDirty}:{projects:Project[];close:()=>void;create:(body:object)=>void;busy:boolean;onDirty:(dirty:boolean)=>void}){
  const [touched,setTouched]=useState(false);
  const [kind,setKind]=useState<Kind|null>(null),[review,setReview]=useState(false),[error,setError]=useState("");
  const [drafts,setDrafts]=useState<Record<Kind,Draft>>({app:blank(),tool:blank(),automation:blank(),code:blank()});
  const dirty=touched||Object.values(drafts).some(d=>!!(d.title||d.prompt||d.flow.steps.some(s=>s.prompt)));
  useEffect(()=>{onDirty(dirty);return()=>onDirty(false);},[dirty,onDirty]);
  useEffect(()=>{const warn=(event:BeforeUnloadEvent)=>{if(dirty){event.preventDefault();event.returnValue="";}};window.addEventListener("beforeunload",warn);return()=>window.removeEventListener("beforeunload",warn);},[dirty]);
  const draft=kind?drafts[kind]:null;
  function change(value:Partial<Draft>){setTouched(true);if(kind)setDrafts(old=>({...old,[kind]:{...old[kind],...value}}));setError("");}
  function leave(){if(!dirty||confirm(tr("Erstellung schließen und den ungespeicherten Entwurf verwerfen?")))close();}
  function select(value:Kind){setKind(value);setReview(false);setError("");}
  function check(){if(kind==="automation"&&draft){const problem=draft.mode==="blocks"?"":flowError(draft.flow);if(problem){setError(problem);return;}setReview(true);return;}if(!draft?.prompt.trim()){setError(tr("Beschreibe kurz, was Lumen für dich erledigen soll."));return;}setReview(true);}
  const idea=ideas.find(i=>i.id===draft?.idea&&tr(i.prompt)===draft?.prompt);
  return <section className="lc-create" aria-label={tr("Neu erstellen")}>
    <div className="lc-actions"><button disabled={busy} onClick={()=>kind?(setKind(null),setReview(false)):leave()}><ArrowLeft size={16}/>{tr(kind?"Zur Auswahl":"Zur Sammlung")}</button><button disabled={busy} onClick={leave}>{tr("Schließen")}</button></div>
    <div className="lc-create-layout"><nav className="lc-create-nav" aria-label={tr("Erstellungsart")}>{(Object.keys(choices) as Kind[]).map(key=>{const c=choices[key];return <button disabled={busy} key={key} aria-current={kind===key?"page":undefined} onClick={()=>select(key)}><c.icon size={17}/>{tr(c.title)}</button>;})}</nav>
    <div className="lc-create-body">
      {!kind||!draft?<><h1>{tr("Was möchtest du erstellen?")}</h1><p className="muted">{tr("Wähle, wie dein neuer Helfer funktionieren soll.")}</p><div className="lc-create-choices">{(Object.keys(choices) as Kind[]).map(key=>{const c=choices[key];return <button key={key} onClick={()=>select(key)}><c.icon size={22}/><strong>{tr(c.title)}</strong><span>{tr(c.text)}</span><ArrowRight size={16}/></button>;})}</div></>:
      review?<><h1>{tr("Passt der Auftrag so?")}</h1><div className="lc-create-review"><h2>{draft.title.trim()||tr(choices[kind].title)}</h2><p className="muted">{tr(choices[kind].title)}</p>{kind==="automation"?(draft.mode==="blocks"?<ol>{draft.blocks.nodes.map(n=><li key={n.id}>{n.title}</li>)}</ol>:<FlowSummary flow={draft.flow}/>):<blockquote>{draft.prompt}</blockquote>}<dl><dt>{tr("Lumen-Projekt")}</dt><dd>{projects.find(p=>p.id===draft.project_id)?.title||tr("Ohne Projekt")}</dd><dt>{tr("Nach dem Anlegen")}</dt><dd>{tr(kind==="automation"?"Pausiert · erst prüfen, dann aktivieren":"Als Entwurf in deiner Sammlung")}</dd></dl></div><p className="muted">{tr("Beim Anlegen werden noch keine Aufträge ausgeführt.")}</p><div className="lc-actions"><button disabled={busy} onClick={()=>setReview(false)}>{tr("Bearbeiten")}</button><button disabled={busy} className="primary" onClick={()=>create({kind,title:draft.title.trim()||tr(choices[kind].title),definition:kind==="automation"?(draft.mode==="blocks"?{flow:JSON.stringify(draft.blocks)}:{prompt:flowPrompt(draft.flow),flow:JSON.stringify(draft.flow)}):{prompt:draft.prompt},project_id:draft.project_id||null})}>{tr("Entwurf anlegen")}</button></div></>:
      <><h1>{tr(choices[kind].title)}</h1><p className="muted">{tr(choices[kind].text)}</p>
        {(kind==="app"||kind==="tool")&&<section className="lc-starting-ideas" aria-label={tr("Startideen")}><p>{tr("Eine Idee zum Starten – oder beschreibe deine eigene")}</p><div className="lc-actions">{ideas.filter(i=>i.kind===kind).map(i=><button key={i.id} disabled={busy} aria-pressed={draft.idea===i.id} onClick={()=>{if(draft.prompt&&draft.prompt!==tr(i.prompt)&&!confirm(tr("Den bisherigen Auftrag durch diese Startidee ersetzen?")))return;change({title:tr(i.title),prompt:tr(i.prompt),idea:i.id});}}>{tr(i.title)}</button>)}</div></section>}
        <form onSubmit={e=>{e.preventDefault();check();}}><fieldset disabled={busy}>
          {kind==="automation"?<><div className="lc-actions"><button type="button" aria-pressed={draft.mode==="blocks"} onClick={()=>change({mode:"blocks"})}>{tr("Manuelle Bausteine")}</button><button type="button" aria-pressed={draft.mode==="routine"} onClick={()=>change({mode:"routine"})}>{tr("Routine mit Zeitplan")}</button></div>{draft.mode==="blocks"?<BlockBuilder value={draft.blocks} change={blocks=>change({blocks})} projects={projects} disabled={busy}/>:<FlowEditor value={draft.flow} change={flow=>change({flow})} disabled={busy}/>}</>:<label>{tr(kind==="app"?"Was soll deine App können?":kind==="tool"?"Was soll dein Werkzeug erledigen?":"Dein Auftrag")}<textarea rows={5} maxLength={20000} autoFocus value={draft.prompt} onChange={e=>change({prompt:e.target.value,idea:""})}/></label>}
          {idea&&<section className="lc-create-example"><h3>{tr(idea.title)}</h3>{kind==="tool"?<p>{tr(idea.input)} → {tr("Dein gespeicherter Auftrag")} → {tr(idea.output)}</p>:<><p>{tr(idea.description)}</p><p className="muted">{tr("Ausprobierbares Beispiel · unabhängig von deiner späteren App")}</p><iframe title={tr("Ausprobierbares Beispiel")} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer" src={"/api/code-library/example-"+idea.id+(locale()==="en-GB"?"-en":"")+"/document"}/></>}</section>}
          {kind==="tool"&&<p className="muted">{tr("Die Anleitung bleibt gleich. Material und Eingaben wählst du bei jedem Durchlauf neu.")}</p>}
          <details className="lc-create-context"><summary>{tr("Name und Lumen-Projekt")}</summary><label>{tr("Name")}<input maxLength={160} placeholder={tr(choices[kind].title)} value={draft.title} onChange={e=>change({title:e.target.value})}/></label><label>{tr("Zu einem Lumen-Projekt hinzufügen")}<select value={draft.project_id} onChange={e=>change({project_id:e.target.value})}><option value="">{tr("Ohne Projekt")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label></details>
          {error&&<p className="error" role="alert">{error}</p>}<div className="lc-actions"><button type="button" onClick={()=>setKind(null)}>{tr("Zurück")}</button><button className="primary">{tr("Weiter zur Prüfung")}<ArrowRight size={16}/></button></div>
        </fieldset></form></>}
    </div></div>
  </section>;
}
