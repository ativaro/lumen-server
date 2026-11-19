import { useEffect, useState } from "react";
import { ArrowRight } from "lucide-react";
import { tr } from "./i18n";
import type { CreationKind, Project } from "./code-library";
import {SentenceBuilder,newSentence,sentenceError,type SentencePlan} from "./code-sentence-editor";
import {newRoutine,routineError} from "./code-sentence-plan";
import ideas from "./code-creation-ideas.json";
import {GoalEntry,type Recommendation} from "./code-goal";
import {FirstProposal} from "./code-first-proposal";
import {isDesktopPresentation} from "./app-routes";

const choices:Record<CreationKind,string>={tool:"Werkzeug",routine:"Zeitpläne & Routinen",automation:"Automation",code:"Code im Projekt"};
type Draft={title:string;prompt:string;project_id:string;idea:string;description:string;blocks:SentencePlan;modified?:boolean};
const routine=()=>{const plan=newRoutine();return {...plan,nodes:plan.nodes.map(n=>({...n,title:tr(n.title),config:n.kind==="ai"?tr(n.config):n.config}))};};
const blank=():Draft=>({title:"",prompt:"",project_id:"",idea:"",description:"",blocks:newSentence()});
export function NewCreation({projects,close,create,busy,onDirty,initialKind,openAutomation}:{openAutomation?:(goal?:string)=>void;initialKind?:CreationKind;projects:Project[];close:()=>void;create:(body:object)=>void;busy:boolean;onDirty:(dirty:boolean)=>void}){
  const embedded=isDesktopPresentation();
  const [automatic,setAutomatic]=useState(false),[touched,setTouched]=useState(false),[goal,setGoal]=useState(""),[goalFirst,setGoalFirst]=useState(false),[showProposal,setShowProposal]=useState(false);
  const [kind,setKind]=useState<CreationKind>(initialKind||"automation"),[review,setReview]=useState(false),[error,setError]=useState("");
  const [drafts,setDrafts]=useState<Record<CreationKind,Draft>>(()=>({tool:blank(),routine:{...blank(),blocks:routine()},automation:blank(),code:blank()}));
  const dirty=!!goal.trim()||touched||Object.values(drafts).some(d=>!!(d.title||d.prompt));
  useEffect(()=>{onDirty(dirty);return()=>onDirty(false);},[dirty,onDirty]);
  useEffect(()=>{const warn=(event:BeforeUnloadEvent)=>{if(dirty){event.preventDefault();event.returnValue="";}};window.addEventListener("beforeunload",warn);return()=>window.removeEventListener("beforeunload",warn);},[dirty]);
  const draft=drafts[kind];
  const isFlow=kind==="automation"||kind==="routine";
  function change(value:Partial<Draft>){setTouched(true);setDrafts(old=>({...old,[kind]:{...old[kind],...value,modified:true}}));setError("");}
  function leave(){if(!dirty||confirm(tr("Erstellung schließen und den ungespeicherten Entwurf verwerfen?")))close();}
  function select(value:CreationKind){setGoalFirst(false);setShowProposal(false);setKind(value);setReview(false);setError("");setDrafts(old=>old[value].prompt?old:{...old,[value]:{...old[value],prompt:goal}});}
  function recommended(p:Recommendation){if((drafts[p.kind].title||drafts[p.kind].prompt||(p.kind==='routine'||p.kind==='automation')&&drafts[p.kind].modified)&&!confirm(tr("Den bisherigen Auftrag durch diesen Vorschlag ersetzen?")))return;if(p.kind==="automation"&&openAutomation){openAutomation(goal);return;}setDrafts(old=>({...old,[p.kind]:{...old[p.kind],title:p.title,prompt:p.kind==='automation'?goal:p.prompt+'\n\n'+tr('Daran prüfen wir das Ergebnis')+':\n'+p.checks.map(c=>'• '+c).join('\n'),...(p.kind==='routine'?{blocks:{...old.routine.blocks,nodes:old.routine.blocks.nodes.map(n=>n.kind==='ai'?{...n,config:p.prompt}:n)}}:{})}}));select(p.kind);setShowProposal(p.kind==='automation');setAutomatic(p.kind==='automation');}
  function save(){
    const definition=isFlow
      ? {flow:JSON.stringify(draft.blocks),...(kind==="routine"?{editor:"routine"}:{})}
      : {prompt:draft.prompt};
    create({kind:kind==="routine"?"automation":kind,title:draft.title.trim()||tr(choices[kind]),description:draft.description.trim(),definition,project_id:draft.project_id||null});
  }
  function check(){
    if(isFlow){
      const problem=kind==="routine"?tr(routineError(draft.blocks)):sentenceError(draft.blocks);
      if(problem){setError(problem);return;}
      save();
    }else if(draft.prompt.trim())setReview(true);
    else setError(tr("Beschreibe kurz, was Lumen für dich erledigen soll."));
  }
  const idea=ideas.find(i=>i.id===draft.idea&&tr(i.prompt)===draft.prompt);
  return <section className="lc-create" aria-label={tr("Neu erstellen")}>
    <header className="lc-create-header">
      <label>{tr("Erstellungsart")}<select aria-label={tr("Erstellungsart")} disabled={busy} value={goalFirst?"goal":kind} onChange={e=>{
        if(e.target.value==="goal"){setGoalFirst(true);setReview(false);setError("");}
        else if(e.target.value==="automation"&&openAutomation){if(!dirty||confirm(tr("Ungespeicherte Änderungen verwerfen?")))openAutomation();}
        else select(e.target.value as CreationKind);
      }}>{(Object.keys(choices) as CreationKind[]).map(key=><option key={key} value={key}>{tr(choices[key])}</option>)}
        <option value="goal">{tr("Art von Lumen vorschlagen lassen")}</option>
      </select></label>
      <button type="button" disabled={busy} onClick={leave}>{tr("Schließen")}</button>
    </header>
    <div className="lc-create-body">
      {goalFirst?<GoalEntry goal={goal} change={setGoal} accept={recommended} manual={()=>select(kind)}/>:review?
        <><h1>{tr("Passt der Auftrag so?")}</h1><div className="lc-create-review"><h2>{draft.title.trim()||tr(choices[kind])}</h2><blockquote>{draft.prompt}</blockquote><dl><dt>{tr("Lumen-Projekt")}</dt><dd>{projects.find(p=>p.id===draft.project_id)?.title||tr("Ohne Projekt")}</dd></dl></div><div className="lc-actions"><button disabled={busy} onClick={()=>setReview(false)}>{tr("Bearbeiten")}</button><button disabled={busy} className="primary" onClick={save}>{tr("Entwurf anlegen")}</button></div></>:
      <><h1>{tr(choices[kind])}</h1>
        {kind==="tool"&&<section className="lc-starting-ideas" aria-label={tr("Startideen")}><p>{tr("Eine Idee zum Starten – oder beschreibe deine eigene")}</p><div className="lc-actions">{ideas.filter(i=>i.kind===kind).map(i=><button key={i.id} disabled={busy} aria-pressed={draft.idea===i.id} onClick={()=>{if(draft.prompt&&draft.prompt!==tr(i.prompt)&&!confirm(tr("Den bisherigen Auftrag durch diese Startidee ersetzen?")))return;change({title:tr(i.title),prompt:tr(i.prompt),idea:i.id});}}>{tr(i.title)}</button>)}</div></section>}
        <div role="form" aria-label={tr("Neu erstellen")}><fieldset disabled={busy}>
          {kind==="automation"&&<details className="lc-create-proposal" open={showProposal} onToggle={e=>setShowProposal(e.currentTarget.open)}><summary>{tr("Mit Lumen entwerfen")}</summary><FirstProposal request={draft.prompt} change={prompt=>change({prompt})} plan={draft.blocks} disabled={busy} automatic={automatic} started={()=>setAutomatic(false)} propose={(blocks,request,signature)=>{
            if(busy||request!==draft.prompt||JSON.stringify(draft.blocks)!==signature)throw Error(tr('Dein Entwurf wurde geändert. Der frühere Vorschlag wird nicht übernommen.'));
            const problem=sentenceError(blocks);if(problem)throw Error(problem);
            change({blocks,title:draft.title||[...request.trim().split('\n')[0]].slice(0,160).join('')});
          }}/></details>}
          {isFlow?<SentenceBuilder value={draft.blocks} change={blocks=>change({blocks})} projects={projects} disabled={busy} routine={kind==="routine"}
            purpose={draft.description} onPurposeChange={description=>change({description})}/>:<label>{tr(kind==="tool"?"Was soll dein Werkzeug erledigen?":"Dein Auftrag")}<textarea rows={5} maxLength={kind==="code"?undefined:20000} autoFocus value={draft.prompt} onChange={e=>change({prompt:e.target.value,idea:""})}/></label>}
          {idea&&<section className="lc-create-example"><h3>{tr(idea.title)}</h3><p>{tr(idea.input)} → {tr("Dein gespeicherter Auftrag")} → {tr(idea.output)}</p></section>}
          {kind==="tool"&&<p className="muted">{tr("Die Anleitung bleibt gleich. Material und Eingaben wählst du bei jedem Durchlauf neu.")}</p>}
          <details className="lc-create-context"><summary>{tr("Name und Lumen-Projekt")}</summary><label>{tr("Name")}<input maxLength={160} placeholder={tr(choices[kind])} value={draft.title} onChange={e=>change({title:e.target.value})}/></label><label>{tr("Zu einem Lumen-Projekt hinzufügen")}<select disabled={embedded} value={draft.project_id} onChange={e=>change({project_id:e.target.value})}><option value="">{tr("Ohne Projekt")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>{embedded&&<p className="muted">{tr("Die Projektwahl ist in diesem Desktopfenster noch nicht verfügbar. Der Entwurf bleibt in deiner persönlichen Code-Sammlung.")}</p>}</details>
          {error&&<p className="error" role="alert">{error}</p>}<div className="lc-actions"><button type="button" className="primary" onClick={check}>{tr(isFlow?"Entwurf speichern":"Weiter zur Prüfung")}{!isFlow&&<ArrowRight size={16}/>}</button>{isFlow&&<small className="muted">{tr("Speichern startet den Ablauf nicht.")}</small>}</div>
        </fieldset></div></>}
    </div>
  </section>;
}
