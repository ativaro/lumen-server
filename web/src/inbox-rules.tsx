import { usePurge } from './purge';
import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,ExternalLink,Plus,Trash2,X} from 'lucide-react';
import {api} from './api';
import {inboxTemplate} from './inbox-template';
import {tr} from './i18n';
import type {InboxMessage} from './inbox-mail';
import type {InboxScope} from './inbox-chat';
import {BlockEditor,type BlockDraft} from './code-block-editor';
import {SentenceBuilder,sentenceError,sentenceValue,type SentencePlan} from './code-sentence-editor';
import {makeNode} from './code-sentence-plan';
import {FirstProposal} from './code-first-proposal';
import {editBody,entryStatus,type Entry,type Project} from './code-library';
import {ruleProposalContext} from './inbox-always';
import './code-library.css';

export function InboxRules({initial,accounts,canCreate,onDirty,onContext,initialTemplate,open=''}:{initialTemplate?:string;open?:string;initial?:InboxMessage|null;accounts:{id:string;title:string;address:string}[];canCreate:boolean;onDirty:(v:boolean)=>void;onContext:(v:InboxScope)=>void}){
 const [rows,setRows]=useState<Entry[]>([]),[next,setNext]=useState<number|null>(null),[entry,setEntry]=useState<Entry|null>(null),[projects,setProjects]=useState<Project[]>([]);
 const [creating,setCreating]=useState(!!initial),[plan,setPlan]=useState<SentencePlan>(()=>blank()),[name,setName]=useState(''),[request,setRequest]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState(''),[review,setReview]=useState(false),[trash,setTrash]=useState(false),[pick,setPick]=useState<Entry[]|null>(null),[reuse,setReuse]=useState<Entry|null>(null);
 const [templates,setTemplates]=useState<{id:string;title:string;description:string;modes:string[]}[]>([]),[policy,setPolicy]=useState('');
 const startedTemplate=useRef('');
 const operation=useRef(crypto.randomUUID()),drafts=useRef(new Map<string,BlockDraft>()),pending=useRef(false);
 function blank():SentencePlan{const start=makeNode('manual');start.title=tr('Wenn eine neue Mail eintrifft');start.config=JSON.stringify({kind:'message',text:'',trigger:{kind:'message',account_id:initial?.account_id||accounts[0]?.id||'',mailbox:initial?.folder||'INBOX',sender:'',...(initial?{sample:{uid:initial.uid,validity:initial.validity}}:{})}});return {version:3,nodes:[start]};}
 async function act(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
 async function load(offset=0){const value=await api<{items:Entry[];next:number|null}>('/inbox/rules?archived='+trash+'&offset='+offset);setRows(old=>offset?[...old,...value.items]:value.items);setNext(value.next);}
 useEffect(()=>{void act(async()=>{await load();const result=await api<Project[]>('/inbox/projects');setProjects(result);setTemplates(await api('/inbox/rule-templates'));if(initialTemplate&&startedTemplate.current!==initialTemplate){await useTemplate(initialTemplate);startedTemplate.current=initialTemplate;}if(open&&startedTemplate.current!==open){startedTemplate.current=open;setEntry(await api<Entry>('/inbox/rules/'+open));}});},[trash,initialTemplate,open]);
 useEffect(()=>{onContext(entry?{area:'rules',resource:entry.id,title:entry.title}:{area:'rules'});},[entry?.id,entry?.revision,onContext]);
 useEffect(()=>{if(!entry)onDirty(creating);return()=>onDirty(false);},[creating,entry,onDirty]);
 const purge=usePurge('rules',()=>void act(()=>load()));
 async function useTemplate(id:string){const value=await inboxTemplate('rule',id);setPlan(value.plan);setName(value.title);setRequest('');setPolicy(value.policy);setCreating(true);setReuse(null);setReview(false);operation.current=crypto.randomUUID();}
 function begin(){setPolicy('');setPlan(blank());setName('');setRequest('');setCreating(true);setReuse(null);setReview(false);operation.current=crypto.randomUUID();}
 function back(){setEntry(null);setPolicy('');setCreating(false);setReuse(null);setReview(false);setPick(null);onDirty(false);void act(()=>load());}
 function check(){const problem=sentenceError(plan);if(problem){setError(problem);return;}if(!['message','calendar'].includes(JSON.parse(plan.nodes[0].config).trigger?.kind)){setError(tr('Wähle eine Mail oder einen Termin als Auslöser.'));return;}setReview(true);}
 async function save(){const title=name.trim()||request.trim().split('\n')[0].slice(0,160)||tr('Meine Mailregel');const definition:Record<string,string>={...(reuse?.definition||{}),flow:JSON.stringify(plan),...(policy?{assistant_policy:policy}:{})};delete definition.editor;const body={kind:'automation',title,definition};const result=await api<Entry>(reuse?'/code-library/'+reuse.id:'/inbox/rules',reuse?{...editBody(reuse),...body,event_settings_version:1}:{id:operation.current,name:title,plan,policy},reuse?'PUT':'POST');setCreating(false);setReview(false);setEntry(result);setReuse(null);onDirty(false);}
 return <section className="code-library li-rules">
  {error&&<p className="error" role="alert">{error}</p>}
  {entry?<><a className="button" href={'?app=code&entry='+entry.id}><ExternalLink size={16}/>{tr('In Code & Automation öffnen')}</a><fieldset disabled={!canCreate} className="li-rule-editor"><BlockEditor key={entry.id+':'+entry.revision} entry={entry} projects={projects} drafts={drafts.current} back={back} saved={setEntry} onDirty={onDirty}/></fieldset></>:creating?<>
   <button disabled={busy} onClick={()=>{if(confirm(tr('Diesen ungespeicherten Entwurf schließen?')))back();}}><ArrowLeft size={16}/>{tr('Zur Regelübersicht')}</button>
   <h2>{tr(review?'Regel prüfen':'Neue Regel')}</h2>
   {reuse&&<p className="li-notice">{tr('Du bearbeitest denselben Ablauf wie in Code. Speichern ersetzt dessen bisherigen Auslöser und pausiert ihn.')}</p>}
   {review?<><p>{name||request.split('\n')[0]||tr('Meine Mailregel')}</p><ol>{plan.nodes.map(n=><li key={n.id}><strong>{n.title}</strong>{['ai','ai_check','agent'].includes(n.kind)?<details><summary>{tr('Auftrag ansehen')}</summary><p>{sentenceValue(n,projects)}</p></details>:<p>{sentenceValue(n,projects)}</p>}</li>)}</ol>{policy&&<p>{tr('Lumen darf')}: {tr(policy==='read'?'Nur Lumen-Inhalte lesen und Vorschläge zeigen':'Zusätzlich persönliche Aufgaben anlegen')}</p>}<p>{tr('Speichern führt nichts aus. Anschließend mit dem gewählten Beispiel testen und einmalig aktivieren.')}</p><button onClick={()=>setReview(false)}>{tr('Bearbeiten')}</button><button className="primary" disabled={busy||!canCreate} onClick={()=>void act(save)}>{tr('Pausiert speichern')}</button></>:<>
    {policy&&<label>{tr('Lumen darf')}<select aria-label={tr('Lumen darf')} value={policy} onChange={e=>setPolicy(e.target.value)}><option value="read">{tr('Nur Lumen-Inhalte lesen und Vorschläge zeigen')}</option><option value="inbox_tasks">{tr('Zusätzlich persönliche Aufgaben anlegen')}</option></select><small>{tr('Kein Mailversand, keine Kontaktänderung, keine externen Dienstwerkzeuge. Änderungen am Ablauf brauchen einen neuen Test.')}</small></label>}
    <details open={!policy}><summary>{tr('Mit Lumen anpassen')}</summary><FirstProposal context={ruleProposalContext} request={request} change={setRequest} plan={plan} disabled={busy||!canCreate} started={()=>{}} propose={(value,submitted,signature)=>{if(submitted!==request||signature!==JSON.stringify(plan))throw Error(tr('Der Entwurf wurde geändert.'));const source=plan.nodes[0];setPlan({...value,nodes:[source,...value.nodes.slice(1)]});if(!name)setName(submitted.split('\n')[0].slice(0,160));}}/></details>
    <SentenceBuilder compactInstructions={!!policy} automaticOnly value={plan} change={setPlan} projects={projects} disabled={busy||!canCreate} dirty/>

    <label>{tr('Name')}<input maxLength={160} value={name} onChange={e=>setName(e.target.value)}/></label><button className="primary" disabled={busy||!canCreate} onClick={check}>{tr('Weiter zur Prüfung')}</button>
   </>}
  </>:<>
   <div className="li-pagehead"><div><h2>{tr('Regeln')}</h2><p>{tr('Post und Termine begleiten – mit denselben Abläufen wie in Code & Automation.')}</p></div><button className="primary" disabled={busy||!canCreate||!accounts.length} onClick={begin}><Plus size={16}/>{tr('Neue Regel')}</button></div>
   <section className="li-rule-templates" aria-label={tr('Was soll Lumen begleiten?')}>{templates.map(item=><button key={item.id} disabled={busy||!canCreate} onClick={()=>void act(()=>useTemplate(item.id))}><strong>{tr(item.title)}</strong><span>{tr(item.description)}</span></button>)}</section>
   <div className="lc-actions"><button disabled={busy||!canCreate} onClick={()=>void act(async()=>{const result=await api<{items:Entry[]}>('/code-library?kind=automation');setPick(result.items.filter(e=>e.manual_blocks));})}>{tr('Vorhandenen Ablauf verwenden')}</button><button onClick={()=>setTrash(v=>!v)}><Trash2 size={16}/>{tr(trash?'Aktive Regeln':'Papierkorb')}</button></div>
   {pick&&<section className="panel"><h3>{tr('Denselben Ablauf als Mailregel verwenden')}</h3>{pick.map(item=><button key={item.id} onClick={()=>void act(async()=>{const value=await api<Entry>('/code-library/'+item.id);const flow=JSON.parse(value.definition.flow);if(flow.version!==3)throw Error(tr('Dieser Ablauf verwendet eine ältere Bausteinform.'));setPlan({...flow,nodes:[blank().nodes[0],...flow.nodes.slice(1)]});setName(value.title);setPolicy(value.definition.assistant_policy||'');setReuse(value);setCreating(true);setPick(null);})}>{item.title}</button>)}<button onClick={()=>setPick(null)}>{tr('Schließen')}</button></section>}
   {trash&&rows.length>0&&<div className="lc-actions"><button disabled={busy||!canCreate} onClick={()=>purge.ask({all:true})}>{tr('Papierkorb leeren')}</button></div>}{purge.dialog}
   {rows.map(item=><div key={item.id} className="li-rule-row"><button className="li-draft-row" disabled={busy} onClick={()=>void act(async()=>setEntry(await api<Entry>('/inbox/rules/'+item.id)))}><span><strong>{item.title}</strong><small>{tr(entryStatus(item))}</small></span><span>{tr('Öffnen')}</span></button>{trash&&<button disabled={busy||!canCreate} aria-label={tr('Endgültig löschen')+': '+item.title} onClick={()=>purge.ask({ids:[item.id]})}><X size={16}/></button>}</div>)}
   {!rows.length&&!busy&&<p className="li-empty">{tr(trash?'Keine Regeln im Papierkorb.':'Noch keine Regeln. Beschreibe, was Lumen mit neuer Post machen soll, oder starte aus einer Mail.')}</p>}{next!==null&&<button disabled={busy} onClick={()=>void act(()=>load(next))}>{tr('Mehr laden')}</button>}
  </>}
 </section>;
}
