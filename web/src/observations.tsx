import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,ArrowRight,Plus,X} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {ContextPicker,type Attachment} from './context-picker';
import {WatchExternalSources,type ExternalSource} from './project-watch-sources';
import './project-watch.css';
import {WatchStatus,type WatchTiming} from './watch-status';
import {WatchPreparation,type Preparation} from './watch-preparation';

type Goal=WatchTiming&{id:string;name:string;prompt:string;revision:number;enabled:boolean;project_id:string|null;source_ids:(string|ExternalSource)[];timezone:string;interval_minutes:number;quiet_start:number;quiet_end:number;project_error:string;preparation?:Preparation};
type Draft=Goal&{sources:Attachment[]};
type ModelBudget={daily_limit:number;reserve:number;max_limit:number;revision:number};
function BudgetSettings({budget,refresh}:{budget:ModelBudget;refresh:()=>Promise<void>}){
 const [limit,setLimit]=useState(String(budget.daily_limit)),[busy,setBusy]=useState(false);
 const [status,setStatus]=useState(''),[error,setError]=useState('');
 useEffect(()=>setLimit(String(budget.daily_limit)),[budget.daily_limit]);
 async function save(event:React.FormEvent){
  event.preventDefault();setBusy(true);setError('');setStatus('');
  try{
   await api('/automation-budget',{daily_limit:Number(limit),revision:budget.revision},'PUT');
   await refresh();setStatus(tr('KI-Budget gespeichert.'));
  }catch(e){setError((e as Error).message);await refresh();}
  finally{setBusy(false);}
 }
 return <details className="watch-timing observation-budget"><summary>{tr('KI-Budget')}</summary>
  <form onSubmit={save}>
   <label>{tr('Automatische Modellaufträge in 24 Stunden')}<input type="number" min={1} max={budget.max_limit} required
     value={limit} onChange={e=>{setLimit(e.target.value);setStatus('')}}/></label>
   <p className="muted">{tr('Davon für fällige Wiedervorlagen reserviert')}: {budget.reserve}. {tr('Einfache Erinnerungen verbrauchen kein KI-Budget.')}</p>
   <button className="secondary" disabled={busy||Number(limit)===budget.daily_limit}>{tr('Speichern')}</button>
   <span role="status">{status}</span>{error&&<p className="error" role="alert">{tr(error)}</p>}
  </form>
 </details>;
}

export function Observations({openProject,onDirty,plan,initialId}:{openProject:(id:string)=>void;onDirty:(value:boolean)=>void;plan:(prompt:string)=>void;initialId?:string}){
 const heading=useRef<HTMLHeadingElement>(null),returnFocus=useRef<HTMLElement|null>(null);
 const [budget,setBudget]=useState<ModelBudget|null>(null);
 const [items,setItems]=useState<Goal[]>([]),[next,setNext]=useState<number|null>(null),[loaded,setLoaded]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [draft,setDraft]=useState<Draft|null>(null),[refs,setRefs]=useState<Attachment[]>([]),[missing,setMissing]=useState<string[]>([]),[external,setExternal]=useState<ExternalSource[]>([]),[dirty,setDirty]=useState(false),[review,setReview]=useState(false);
 useEffect(()=>{onDirty(dirty);return()=>onDirty(false)},[dirty,onDirty]);
 async function load(offset=0){try{const page=await api<{items:Goal[];next_offset:number|null;budget:ModelBudget}>('/observations?offset='+offset);setItems(old=>offset?[...old,...page.items]:page.items);setNext(page.next_offset);setBudget(page.budget);setLoaded(true);setError('')}catch(e){setError((e as Error).message)}}
 async function edit(goal:Pick<Goal,'id'|'project_id'>){returnFocus.current=document.activeElement as HTMLElement;if(goal.project_id){openProject(goal.project_id);return}setBusy(true);setError('');try{const value=await api<Draft>('/observations/'+goal.id);setDraft(value);setRefs(value.sources.map(source=>({...source,mode:'reference'})));setMissing(value.source_ids.filter((source):source is string=>typeof source==='string'&&!value.sources.some(item=>item.id===source)));setExternal(value.source_ids.filter((s):s is ExternalSource=>typeof s!=='string'));setDirty(false);setReview(false)}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 useEffect(()=>{void load();},[]);
 useEffect(()=>{const id=initialId||new URLSearchParams(location.search).get('observation');if(loaded&&id)void edit(items.find(item=>item.id===id)||{id,project_id:null})},[loaded,initialId]);
 useEffect(()=>{const id=new URLSearchParams(location.search).get('observe_proposal');if(!id)return;const controller=new AbortController();void api<{id:string;configuration:{title:string}&Goal;sources:Attachment[]}>('/observations/proposals/'+id,undefined,undefined,controller.signal).then(value=>{if(controller.signal.aborted)return;setDraft({...value.configuration,id:value.id,name:value.configuration.title,project_id:null,sources:value.sources});setRefs(value.sources.map(source=>({...source,mode:'reference'})));setExternal(value.configuration.source_ids.filter((source):source is ExternalSource=>typeof source!=='string'));setMissing([]);setDirty(true);setReview(false)}).catch(e=>{if(!controller.signal.aborted)setError((e as Error).message)});return()=>controller.abort()},[]);
 useEffect(()=>{if(draft)heading.current?.focus()},[draft?.id]);
 function create(){returnFocus.current=document.activeElement as HTMLElement;setDraft({id:crypto.randomUUID(),name:'',prompt:'',revision:0,enabled:false,project_id:null,source_ids:[],sources:[],timezone:Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC',interval_minutes:15,quiet_start:22,quiet_end:7,project_error:''});setRefs([]);setMissing([]);setExternal([]);setDirty(false);setReview(false);setError('')}
 function change(value:Partial<Draft>){setDraft(old=>old?{...old,...value}:old);setDirty(true);setReview(false)}
 function close(){if(dirty&&!confirm(tr('Ungespeichertes Thema verwerfen?')))return;setDraft(null);setDirty(false);requestAnimationFrame(()=>returnFocus.current?.isConnected&&returnFocus.current.focus());const url=new URL(location.href);url.searchParams.delete('observation');url.searchParams.delete('observe_proposal');history.replaceState(null,'',url)}
 async function save(enabled:boolean){if(!draft||busy)return;setBusy(true);setError('');try{await api('/observations/'+draft.id,{revision:draft.revision,title:draft.name.trim()||draft.prompt.trim().slice(0,100),prompt:draft.prompt,enabled,source_ids:[...refs.map(source=>source.id),...missing,...external],preparation:draft.preparation||{},timezone:draft.timezone,interval_minutes:draft.interval_minutes,quiet_start:draft.quiet_start,quiet_end:draft.quiet_end},'PUT');setDirty(false);setDraft(null);const url=new URL(location.href);url.searchParams.delete('observation');url.searchParams.delete('observe_proposal');history.replaceState(null,'',url);await load()}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 async function pause(item:Goal){setBusy(true);setError('');try{await api('/observations/'+item.id,{title:item.name,prompt:item.prompt,revision:item.revision,enabled:false,source_ids:item.source_ids,preparation:item.preparation||{},timezone:item.timezone,interval_minutes:item.interval_minutes,quiet_start:item.quiet_start,quiet_end:item.quiet_end},'PUT');await load()}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 const valid=missing.length===0&&!!draft?.prompt.trim()&&refs.length+external.length>0&&refs.length+external.length<=20;
 return <section className="observations">
  <div className="section-title"><h2 ref={heading} tabIndex={-1}>{tr(draft?'Dein Thema':'Wobei soll Lumen mitdenken?')}</h2>{!draft&&<button className="primary" onClick={create}><Plus size={16}/>{tr('Thema hinzufügen')}</button>}</div>
  {error&&<p className="error" role="alert">{error}</p>}
  {draft?<>{draft.revision>0&&!dirty&&<WatchStatus value={draft}/>}<button className="text-button" disabled={busy} onClick={close}><ArrowLeft size={15}/>{tr('Zurück zu den Themen')}</button><fieldset disabled={busy} className="observation-editor">
    <label>{tr('Worauf soll Lumen achten?')}<textarea rows={4} maxLength={4000} value={draft.prompt} onChange={e=>change({prompt:e.target.value})}/></label>
    <label>{tr('Titel · optional')}<input maxLength={100} value={draft.name} onChange={e=>change({name:e.target.value})}/></label>
    <h3>{tr('Diese Quellen darf Lumen verwenden')}</h3><p className="muted">{tr('Nur deine Auswahl. Originale und Freigaben bleiben erhalten.')}</p>
    <ContextPicker value={refs} change={value=>{setRefs(value);setDirty(true);setReview(false)}} referenceOnly kinds={['file','note']} label="Dateien & Notizen auswählen"/>
    {missing.length>0&&<p className="error" role="alert">{tr("Eine gewählte Quelle ist nicht mehr verfügbar. Pausieren erhält die Auswahl.")} <button type="button" onClick={()=>{setMissing([]);setDirty(true);setReview(false)}}>{tr("Fehlende Quellen aus der Auswahl entfernen")}</button></p>}
    <div className="observation-sources">{refs.map(source=><span key={source.id}>{source.title}<button type="button" aria-label={tr('Quelle entfernen')+': '+source.title} onClick={()=>{setRefs(old=>old.filter(item=>item.id!==source.id));setDirty(true);setReview(false)}}><X size={14}/></button></span>)}</div>
    <WatchExternalSources value={external} change={value=>{setExternal(value);setDirty(true);setReview(false)}}/>
    <WatchPreparation value={draft.preparation||{}} change={preparation=>change({preparation})} hasMail={external.some(source=>source.kind==='inbox')}/>
    <details className="watch-timing"><summary>{tr('Zeitpunkt und Ruhezeiten')}</summary><div className="watch-clock"><label>{tr('Prüfintervall in Minuten')}<input type="number" min={15} max={525600} value={draft.interval_minutes} onChange={e=>change({interval_minutes:Number(e.target.value)})}/></label><label>{tr('Ruhezeit ab')}<input type="number" min={0} max={23} value={draft.quiet_start} onChange={e=>change({quiet_start:Number(e.target.value)})}/></label><label>{tr('Ruhezeit bis')}<input type="number" min={0} max={23} value={draft.quiet_end} onChange={e=>change({quiet_end:Number(e.target.value)})}/></label><label>{tr('Zeitzone')}<input maxLength={80} value={draft.timezone} onChange={e=>change({timezone:e.target.value})}/></label></div></details>
    {review&&<div className="watch-review"><h3>{tr('So bleibt Lumen für dich dran')}</h3><p>{draft.prompt}</p><p>{refs.length+external.length} {tr('ausgewählte Quellen')} · {draft.timezone}</p><p className="muted">{tr('Lumen prüft relevante Änderungen. Gewählte Vorbereitungen werden automatisch gespeichert; Versand und Änderungen an Originalen bleiben ausgeschlossen.')}</p></div>}
    <div className="watch-actions"><button type="button" className="primary" disabled={!valid} onClick={()=>review?void save(true):setReview(true)}>{tr(review?'Für mich mitdenken':'Auswahl prüfen')}<ArrowRight size={15}/></button>{draft.enabled&&<button type="button" onClick={()=>void save(false)}>{tr('Pausieren')}</button>}<button type="button" disabled={!draft.prompt.trim()} onClick={()=>plan(tr('Plane ein persönliches Mitdenken-Thema für mich. Mein Ziel: ')+draft.prompt+'\n'+tr('Gewählte Quellen: ')+JSON.stringify([...refs.map(source=>({id:source.id,kind:source.kind,title:source.title})),...external])+'\n'+tr('Bereite einen Vorschlag mit Link zur Prüfung vor. Aktiviere nichts.'))}>{tr('Mit Lumen planen')}</button></div>
  </fieldset></>:<>{!loaded&&!error&&<p role="status">{tr('Themen werden geladen …')}</p>}{loaded&&!items.length&&<p className="muted">{tr('Formuliere ein Ziel und wähle Quellen. Lumen bleibt für dich dran.')}</p>}
    {budget&&<BudgetSettings budget={budget} refresh={()=>load()}/>}
    {items.map(item=><article className="observation-row" key={item.id}><div><h3>{item.name}</h3><p>{item.prompt}</p><small className="muted">{tr(item.enabled?'Aktiv':'Pausiert')} · {item.source_ids.length} {tr('Quellen')}{item.project_id?' · '+tr('Projekt'):''}</small><WatchStatus value={item} compact/>{item.project_error&&<p role="alert" className="error">{tr(item.project_error)}</p>}</div>{item.enabled&&!item.project_id&&<button className="text-button" disabled={busy} onClick={()=>void pause(item)}>{tr('Thema pausieren')}</button>}<button className="secondary" disabled={busy} onClick={()=>void edit(item)}>{tr('Anpassen')}<ArrowRight size={15}/></button></article>)}{next!==null&&<button disabled={busy} onClick={()=>void load(next)}>{tr('Weitere Themen')}</button>}
  </>}
 </section>
}
