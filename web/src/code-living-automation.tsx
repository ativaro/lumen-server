import {useEffect,useRef,useState} from 'react';
import {api,waitingTurn} from './api';
import {tr} from './i18n';
import {editBody,type Entry,type Project} from './code-library';
import {BlockEditor,type BlockDraft} from './code-block-editor';
import {FirstProposal} from './code-first-proposal';
import {SentenceBuilder,newSentence,sentenceError,type SentencePlan} from './code-sentence-editor';
import {makeNode} from './code-sentence-plan';
import type {BlockTrigger} from './code-schedule-control';
import {isDesktopPresentation,presentationLink} from './app-routes';
import {CodeTrashAction} from './code-management';

type Draft={title:string;description:string;project_id:string|null;plan:SentencePlan};
function readDraft(entry?:Entry):Draft{
  if(entry)return {title:entry.title,description:entry.description,project_id:entry.project_id,plan:JSON.parse(entry.definition.flow)};
  const plan=newSentence(),action=makeNode('notify');
  plan.nodes.push({...action,title:tr(action.title)});
  return {title:tr('Neue Automation'),description:'',project_id:null,plan};
}
function definition(draft:Draft,entry?:Entry){
  return {kind:'automation' as const,title:draft.title.trim(),description:draft.description.trim(),project_id:draft.project_id,
    definition:{...entry?.definition,flow:JSON.stringify(draft.plan)}};
}
export function LivingAutomation({initial,initialPrompt="",projects,onDirty,back}:{initial?:Entry;initialPrompt?:string;projects:Project[];onDirty:(dirty:boolean)=>void;back:()=>void}){
  const [entry,setEntry]=useState(initial),[draft,setDraft]=useState(()=>readDraft(initial));
  const [baseline,setBaseline]=useState(()=>JSON.stringify(draft)),[request,setRequest]=useState(initialPrompt);
  const [proposeOnOpen,setProposeOnOpen]=useState(!!initialPrompt);
  const [saving,setSaving]=useState(false),[saveError,setSaveError]=useState(''),[statusError,setStatusError]=useState('');
  const [trigger,setTrigger]=useState<BlockTrigger|null>(null),[loading,setLoading]=useState(!!initial),[busy,setBusy]=useState(false);
  const [details,setDetails]=useState<'test'|'history'|null>(null),[refresh,setRefresh]=useState(0);
  const [running,setRunning]=useState(false),[waiting,setWaiting]=useState<string>();
  const advancedDrafts=useRef(new Map<string,BlockDraft>()),mounted=useRef(true),writing=useRef(false),operation=useRef(''),creating=useRef<Draft|null>(null);
  const signature=JSON.stringify(draft),dirty=signature!==baseline;
  const problem=sentenceError(draft.plan)||(!draft.title.trim()?tr('Bitte einen Namen eingeben.'):'');
  const scheduled=!!JSON.parse(draft.plan.nodes[0].config).trigger;
  const locked=loading||busy||!!trigger?.enabled||running||!!statusError;
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  useEffect(()=>{
    if(details)return;
    const unsaved=dirty||saving||!!request.trim();onDirty(unsaved);
    const warn=(e:BeforeUnloadEvent)=>{if(unsaved){e.preventDefault();e.returnValue='';}};
    window.addEventListener('beforeunload',warn);
    return()=>{onDirty(false);window.removeEventListener('beforeunload',warn);};
  },[dirty,saving,request,onDirty,details]);
  useEffect(()=>{
    if(!entry||details)return;
    const c=new AbortController(),base='/code-library/'+entry.id;
    setStatusError('');
    Promise.all([api<BlockTrigger>(base+'/block-trigger',undefined,undefined,c.signal),api<Parameters<typeof waitingTurn>[0][]>(base+'/block-runs',undefined,undefined,c.signal)])
      .then(([value,runs])=>{if(!c.signal.aborted){setTrigger(value);setRunning(runs.some(r=>['running','waiting_approval'].includes(r.state)));setWaiting(runs.map(waitingTurn).find(Boolean));}})
      .catch(e=>{if(!c.signal.aborted)setStatusError(e.message);})
      .finally(()=>{if(!c.signal.aborted)setLoading(false);});
    return()=>c.abort();
  },[entry?.id,entry?.revision,details,refresh]);

  useEffect(()=>{
    if(!dirty||problem||locked||saveError||saving||details||entry&&trigger?.entry_revision!==entry.revision)return;
    const timer=setTimeout(async()=>{
      if(writing.current)return;
      writing.current=true;setSaving(true);
      // Replay an uncertain first POST with exactly the same payload and operation ID.
      const snapshot=entry?draft:(creating.current??=draft);
      try{
        let result:Entry;
        if(entry){
          result=await api<Entry>('/code-library/'+entry.id,{...editBody(entry,definition(snapshot,entry)),paused_trigger_revision:trigger!.revision,event_settings_version:1},'PUT');
        }else{
          if(!operation.current)operation.current=crypto.randomUUID();
          result=await api<Entry>('/code-library?operation_id='+operation.current,definition(snapshot));
          creating.current=null;
        }
        if(mounted.current){setBaseline(JSON.stringify(snapshot));setEntry(result);setTrigger(null);}
      }catch(e){
        const status=(e as {status?:number}).status;
        if(!entry&&status&&status>=400&&status<500&&status!==409){creating.current=null;operation.current='';}
        if(mounted.current)setSaveError((e as Error).message);
      }
      finally{writing.current=false;if(mounted.current)setSaving(false);}
    },500);
    return()=>clearTimeout(timer);
  },[signature,baseline,problem,locked,saveError,saving,entry,trigger,details]);
  function change(patch:Partial<Draft>){setDraft(old=>({...old,...patch}));}
  function adopt(entry:Entry){const next=readDraft(entry);setEntry(entry);setDraft(next);setBaseline(JSON.stringify(next));setSaveError('');}
  async function reload(){
    if(!entry||dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen?')))return;
    setBusy(true);
    try{const current=await api<Entry>('/code-library/'+entry.id);if(mounted.current){adopt(current);setRefresh(x=>x+1);}}
    catch(e){if(mounted.current)setStatusError((e as Error).message);}
    finally{if(mounted.current)setBusy(false);}
  }
  async function toggle(enabled:boolean){
    if(!entry||!trigger||busy||dirty||saving)return;
    setBusy(true);setStatusError('');
    try{
      await api('/code-library/'+entry.id+'/block-trigger',{revision:entry.revision,trigger_revision:trigger.revision,enabled,...(!enabled&&running?{pause_runs:true}:{})},'PATCH');
      if(mounted.current)setRefresh(x=>x+1);
    }catch(e){if(mounted.current)setStatusError((e as Error).message);}
    finally{if(mounted.current)setBusy(false);}
  }
  if(details&&entry)return <BlockEditor entry={entry} projects={projects} drafts={advancedDrafts.current} onDirty={onDirty} saved={adopt}
    onArchived={back} showResults prepareTest={details==='test'} backLabel="Zum Satz" back={()=>{setDetails(null);setRefresh(x=>x+1);}}/>;
  const persisted=!!entry&&!dirty&&!saving&&!problem,ready=!!trigger?.test_run_id&&trigger.entry_revision===entry?.revision;
  const status=saving?tr('Wird gespeichert …'):saveError?tr('Speichern fehlgeschlagen'):dirty?(problem||tr('Änderungen werden gespeichert …')):entry?tr('Gespeichert'):tr('Noch nicht angelegt');
  return <article className="lc-living-editor">
    <header className="lc-living-head"><div><small>{tr('Automation')}</small><h1>{draft.title||tr('Neue Automation')}</h1><p role="status">{tr(trigger?.enabled?'Aktiv':'Pausiert')} · {status}</p>{waiting&&<p role="status"><strong>{tr('Wartet auf Erlaubnis')}</strong> · <a href={presentationLink('/?app=conversations&task='+waiting)}>{tr('Ansehen und erlauben')}</a></p>}</div>
      <button className="primary" disabled={!persisted||!trigger||busy||loading||!!statusError}
        onClick={()=>{if(trigger?.enabled||running)void toggle(false);else if(scheduled&&ready)void toggle(true);else setDetails('test');}}>
        {tr(running?'Durchlauf pausieren':trigger?.enabled?'Pausieren':scheduled&&ready?'Aktivieren':scheduled?'Vor Aktivierung testen':'Testlauf')}</button></header>
    {saveError&&<p role="alert" className="error">{saveError} <button onClick={()=>setSaveError('')}>{tr('Erneut versuchen')}</button>{entry&&<button onClick={()=>void reload()}>{tr('Neu laden')}</button>}</p>}
    {statusError&&<p role="alert" className="error">{statusError} <button disabled={busy} onClick={()=>void reload()}>{tr('Neu laden')}</button></p>}
    <details className="lc-create-proposal" open={initialPrompt?true:undefined}><summary>{tr('Mit Lumen entwerfen')}</summary><FirstProposal request={request} change={setRequest} plan={draft.plan} automatic={proposeOnOpen} started={()=>setProposeOnOpen(false)} disabled={locked}
      propose={(plan,text,before)=>{if(locked||request!==text||JSON.stringify(draft.plan)!==before)throw Error(tr('Dein Entwurf wurde geändert. Der frühere Vorschlag wird nicht übernommen.'));const issue=sentenceError(plan);if(issue)throw Error(issue);change({plan,...(draft.title===tr('Neue Automation')?{title:[...text.trim().split('\n')[0]].slice(0,160).join('')}:{})});setRequest('');}}/></details>
    <SentenceBuilder living value={draft.plan} change={plan=>change({plan})} projects={projects} disabled={locked} purpose={draft.description} onPurposeChange={description=>change({description})} dirty={dirty} entryId={entry?.id} revision={entry?.revision} zone={entry&&JSON.stringify(draft.plan)===JSON.stringify(JSON.parse(entry.definition.flow))?entry.condition_zone:undefined}/>
    <details className="lc-create-context"><summary>{tr('Name und Lumen-Projekt')}</summary>
      <label>{tr('Name')}<input value={draft.title} maxLength={160} disabled={locked} onChange={e=>change({title:e.target.value})}/></label>
      <label>{tr('Lumen-Projekt')}<select value={draft.project_id||''} disabled={locked||isDesktopPresentation()} onChange={e=>change({project_id:e.target.value||null})}><option value="">{tr('Ohne Projekt')}</option>{draft.project_id&&!projects.some(p=>p.id===draft.project_id)&&<option value={draft.project_id}>{tr('Zugeordnetes Projekt')}</option>}{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>
    </details>
    {entry&&<footer className="lc-actions"><button disabled={!persisted||busy} onClick={()=>setDetails('history')}>{tr('Durchläufe und Details')}</button>
      <CodeTrashAction entry={entry} disabled={dirty||saving||busy} changed={back}/></footer>}
  </article>;
}
