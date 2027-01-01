import { useEffect, useRef, useState, Suspense } from 'react';
import {ArrowLeft,ListTodo,Plus,RefreshCw,Workflow} from 'lucide-react';
import {api} from './api';
import {locale,tr} from './i18n';
import {usePurge} from './purge';
import { InChat } from "./chat-links";
import { Empty, later } from './ui';
import type {InboxScope} from './inbox-chat';
import type {InboxMessage} from './inbox-mail';
const InboxTaskAutomation=later(()=>import('./inbox-task-automation').then(m=>({default:m.InboxTaskAutomation})));
type InboxTask = {id:string;operation_id:string;title:string;due:string|null;done:boolean;trashed:boolean;state:'pending'|'ready';revision:number;source_id:string|null};
const dueDate = (day:string) => new Date(day+'T00:00:00Z').toLocaleDateString(locale(),{dateStyle:'medium',timeZone:'UTC'});
const emptyTask = () => ({operation_id:crypto.randomUUID(),title:'',body:'',due:'',source_id:null as string|null});

export function InboxTasks({initialId,canCreate,onDirty,onContext,source}:{initialId?:string|null;canCreate:boolean;onDirty:(value:boolean)=>void;onContext:(scope:InboxScope)=>void;source?:InboxMessage}) {
  const [rows,setRows]=useState<InboxTask[]>([]),[next,setNext]=useState<number|null>(null),[trash,setTrash]=useState(false);
  const [selected,setSelected]=useState<InboxTask|null>(null),[body,setBody]=useState(''),[bodyError,setBodyError]=useState(''),[reading,setReading]=useState(false),[reload,setReload]=useState(0);
  const [editingId,setEditingId]=useState<string|null>(null),[editingRevision,setEditingRevision]=useState(0);
  const [creating,setCreating]=useState(false),[draft,setDraft]=useState(emptyTask),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const alive=useRef(true),pending=useRef(false);
  const [detail,setDetail]=useState(!!initialId),readingPane=useRef<HTMLElement|null>(null),lastTaskButton=useRef<HTMLButtonElement|null>(null),newTaskButton=useRef<HTMLButtonElement|null>(null),wasCreating=useRef(false);
  const [automating,setAutomating]=useState(false),[template,setTemplate]=useState(''),[filter,setFilter]=useState('open'),[query,setQuery]=useState(''),[loading,setLoading]=useState(true);
  const cache=useRef(new Map<string,string>()),sequence=useRef(0),loadingRequest=useRef<AbortController|null>(null),writes=useRef(new Set<string>()),[mutating,setMutating]=useState<string[]>([]),[automationDirty,setAutomationDirty]=useState(false);
  const hasBody=!!selected&&cache.current.has(selected.id+':'+selected.revision);
  const dirty=automationDirty||creating&&(editingId?draft.title!==selected?.title||draft.body!==body||draft.due!==(selected?.due||''):!!(draft.title||draft.body||draft.due));
  const today=new Date().toLocaleDateString('sv-SE');
  const visibleRows=rows.filter(t=>t.trashed===trash&&(trash||filter==='all'||(filter==='done'?t.done:!t.done&&(filter!=='due'||!!t.due&&t.due<=today)))&&t.title.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const emptyLabel=query.trim()?'Keine Aufgaben für diese Suche.':trash?'Keine Aufgaben im Papierkorb.':filter==='done'?'Noch keine erledigten Aufgaben.':filter==='due'?'Heute sind keine Aufgaben fällig oder überfällig.':filter==='open'?'Keine offenen Aufgaben.':'Noch keine persönlichen Inbox-Aufgaben.';
  useEffect(()=>onContext({area:"tasks",resource:selected?.id,title:selected?.title}),[selected?.id,selected?.title,onContext]);
  useEffect(()=>{if(source){setDraft({...emptyTask(),title:source.subject.slice(0,300),body:(source.body||'').slice(0,12000),source_id:source.reference_id});setCreating(true);}},[source?.reference_id]);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{
    const closed=wasCreating.current&&!creating;wasCreating.current=creating;
    if(creating)return;
    const narrow=window.matchMedia('(max-width:600px)').matches;
    if(detail&&selected){readingPane.current?.scrollTo({top:0});if(narrow||closed)readingPane.current?.focus({preventScroll:true});if(narrow)readingPane.current?.scrollIntoView({block:'start'});}
    else if(closed)newTaskButton.current?.focus();
    else if(narrow&&lastTaskButton.current?.isConnected){lastTaskButton.current.focus({preventScroll:true});lastTaskButton.current.scrollIntoView({block:'nearest'});}
  },[detail,selected?.id,creating]);
  useEffect(()=>{onDirty(dirty||busy);return()=>onDirty(false);},[dirty,busy,onDirty]);
  async function act(fn:()=>Promise<void>){
    if(pending.current)return;pending.current=true;setBusy(true);setError('');
    try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}
    finally{pending.current=false;if(alive.current)setBusy(false);}
  }
  function cacheBody(key:string,value:string){cache.current.delete(key);cache.current.set(key,value);while(cache.current.size>40)cache.current.delete(cache.current.keys().next().value!);}
  async function load(value=trash,offset=0){
    loadingRequest.current?.abort();const request=new AbortController();loadingRequest.current=request;
    const token=++sequence.current;setLoading(true);
    try{const q=new URLSearchParams({trash:String(value),offset:String(offset),status:filter,search:query,on:new Date().toLocaleDateString('sv-SE')});
      const page=await api<{items:InboxTask[];next:number|null}>('/inbox/tasks?'+q,undefined,undefined,request.signal);
      if(!alive.current||token!==sequence.current)return;
      setRows(old=>offset?[...old,...page.items]:page.items);setNext(page.next);
    }catch(e){if(alive.current&&!request.signal.aborted&&token===sequence.current)setError((e as Error).message);}
    finally{if(alive.current&&token===sequence.current)setLoading(false);}
  }
  useEffect(()=>{const timer=setTimeout(()=>void load(),query?150:0);return()=>{clearTimeout(timer);loadingRequest.current?.abort();++sequence.current;};},[trash,filter,query]);
  useEffect(()=>{if(!initialId)return;const c=new AbortController();void api<InboxTask>('/inbox/tasks/'+initialId,undefined,undefined,c.signal).then(value=>{setSelected(value);setDetail(true);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[initialId]);
  useEffect(()=>{
    setBodyError('');setReading(false);
    if(!selected||selected.state!=='ready'){setBody('');return;}
    const key=selected.id+':'+selected.revision,cached=cache.current.get(key);
    setBody(cached||'');if(cached!==undefined)return;
    const c=new AbortController();setReading(true);
    void api<{body:string}>('/inbox/tasks/'+selected.id+'/content',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted){cacheBody(key,v.body);setBody(v.body);}}).catch(e=>{if(!c.signal.aborted)setBodyError(e.message);}).finally(()=>{if(!c.signal.aborted)setReading(false);});
    return()=>c.abort();
  },[selected?.id,selected?.revision,selected?.state,reload]);
  async function change(values:{done?:boolean;trashed?:boolean},target=selected){
    if(!target||writes.current.has(target.id))return;writes.current.add(target.id);
    const optimistic={...target,...values};setMutating(ids=>[...ids,target.id]);
    setRows(old=>old.map(t=>t.id===target.id?optimistic:t));setSelected(old=>old?.id===target.id?optimistic:old);
    try{const value=await api<InboxTask>('/inbox/tasks/'+target.id,{revision:target.revision,done:target.done,trashed:target.trashed,...values},'PATCH');
      if(!alive.current)return;const cached=cache.current.get(target.id+':'+target.revision);if(cached!==undefined)cacheBody(value.id+':'+value.revision,cached);
      setSelected(old=>old?.id===target.id?value:old);setRows(old=>value.trashed===trash?old.map(t=>t.id===value.id?value:t):old.filter(t=>t.id!==value.id));
    }catch(e){if(alive.current){setRows(old=>old.map(t=>t.id===target.id?target:t));setSelected(old=>old?.id===target.id?target:old);setError((e as Error).message);}}
    finally{writes.current.delete(target.id);if(alive.current)setMutating(ids=>ids.filter(id=>id!==target.id));}
  }
  const purge=usePurge('tasks',()=>{setSelected(null);setDetail(false);void load();});
  if(automating)return <Suspense fallback={<p role="status">{tr('Automation wird geladen …')}</p>}><InboxTaskAutomation task={template?undefined:selected||undefined} template={template||undefined} canCreate={canCreate} onDirty={setAutomationDirty} close={()=>{setAutomating(false);setAutomationDirty(false);}}/></Suspense>;
  return <section className="li-personal-tasks" data-detail={detail} data-editing={creating} aria-label={tr('Persönliche Inbox-Aufgaben')}>
    <p className="muted">{tr('Deine Aufgaben im Blick. Lumen kann deinen Tag vorbereiten und Fristen begleiten.')}</p>
    <div className="inbox-toolbar">
      <div className="segmented" aria-label={tr('Aufgabenansichten')}>
        {[['open','Offen'],['due','Heute & überfällig'],['done','Erledigt'],['all','Alle']].map(([value,label])=><button key={value} disabled={creating} aria-pressed={!trash&&filter===value} onClick={()=>{setTrash(false);setFilter(value);}}>{tr(label)}</button>)}
        <button disabled={creating} aria-pressed={trash} onClick={()=>{setTrash(true);setFilter('all');}}>{tr('Papierkorb')}</button>
      </div>
      {trash&&!query&&visibleRows.length>0&&<button disabled={!canCreate||busy} onClick={()=>void act(()=>purge.ask({all:true}))}>{tr('Papierkorb leeren')}</button>}
      <input type="search" aria-label={tr('Aufgaben suchen')} placeholder={tr('Aufgaben suchen …')} value={query} onChange={e=>setQuery(e.target.value)}/>
      <button disabled={busy||creating} onClick={()=>void act(async()=>{await load();if(selected){cache.current.delete(selected.id+':'+selected.revision);const value=await api<InboxTask>('/inbox/tasks/'+selected.id);if(alive.current){setSelected(value);setReload(v=>v+1);}}})}><RefreshCw size={16}/>{tr('Aktualisieren')}</button>
      <button className="primary" ref={newTaskButton} disabled={busy||creating||!canCreate} onClick={()=>{setEditingId(null);setEditingRevision(0);setDraft(emptyTask());setCreating(true);setError('');}}><Plus size={16}/>{tr('Neue Aufgabe')}</button>
    </div>
    {!creating&&!trash&&<section className="li-rule-templates li-task-presets" aria-label={tr('Aufgaben automatisch begleiten')}>{[['task_day','Meinen Tag planen','Lumen ordnet offene Aufgaben und schlägt nächste Schritte vor.'],['task_due','Fristen im Blick','Lumen begleitet anstehende und überfällige Aufgaben.']].map(([id,title,description])=><button key={id} disabled={!canCreate||busy} onClick={()=>{setTemplate(id);setAutomating(true);}}><strong>{tr(title)}</strong><span>{tr(description)}</span></button>)}</section>}
    {error&&<p className="error" role="alert">{tr(error)}</p>}
    {busy&&<p role="status">{tr('Aufgaben werden gespeichert oder geladen …')}</p>}
    {creating?<section className="panel inbox-compose"><h2>{tr(editingId?'Aufgabe bearbeiten':'Neue Inbox-Aufgabe')}</h2><form onSubmit={event=>{event.preventDefault();void act(async()=>{
      if([...draft.title].length>300)throw Error(tr('Titel: höchstens 300 Zeichen.'));
      if([...draft.body].length>12000||new TextEncoder().encode(draft.body).length>48000)throw Error(tr('Aufgabeninhalt: höchstens 12.000 Zeichen und 48.000 UTF-8-Bytes.'));
      const value=await api<InboxTask>('/inbox/tasks'+(editingId?'/'+editingId:''),{...draft,due:draft.due||null,...(editingId?{revision:editingRevision}:{})},editingId?'PUT':'POST');
      if(!alive.current)return;cacheBody(value.id+':'+value.revision,draft.body);setDraft(emptyTask());setCreating(false);setTrash(false);if(!editingId){setFilter('open');setQuery('');}setSelected(value);setDetail(true);setRows(old=>[value,...old.filter(t=>t.id!==value.id)]);
    });}}>
      <label>{tr('Titel der Aufgabe')}<input autoFocus required maxLength={600} value={draft.title} disabled={busy} onChange={e=>setDraft({...draft,title:e.target.value})}/></label>
      <label>{tr('Aufgabeninhalt')}<textarea rows={6} maxLength={24000} value={draft.body} disabled={busy} onChange={e=>setDraft({...draft,body:e.target.value})}/></label>
      <p className="muted">{tr('Bis zu 12.000 Zeichen. Du kannst den Inhalt später bearbeiten.')}</p>
      <label>{tr('Fällig am (optional)')}<input type="date" value={draft.due} disabled={busy} onChange={e=>setDraft({...draft,due:e.target.value})}/></label>
      <p className="muted">{tr('Bei einem Fehler bleiben deine Eingaben erhalten.')}</p>
      <div className="inline-actions"><button className="primary" type="submit" disabled={busy||!draft.title.trim()}>{tr('Aufgabe speichern')}</button><button type="button" disabled={busy} onClick={()=>{if(!dirty||confirm(tr('Ungespeicherte Änderungen verwerfen?'))){setDraft(emptyTask());setCreating(false);setError('');}}}>{tr('Abbrechen')}</button></div>
    </form></section>:<div className="inbox-columns">
      <section className="panel inbox-list"><h2>{tr(trash?'Papierkorb':'Deine Aufgaben')}</h2>
        {!visibleRows.length&&!loading&&<div role="status"><p>{tr(emptyLabel)}</p>{query.trim()&&<button onClick={()=>setQuery('')}>{tr('Suche zurücksetzen')}</button>}</div>}
        {loading&&<p role="status">{tr('Aufgaben werden aktualisiert …')}</p>}
        {visibleRows.map(t=><div className={'li-task-row'+(selected?.id===t.id?' active':'')} key={t.id}>
          {!trash&&<input type="checkbox" aria-label={tr('Erledigt')+': '+t.title} checked={t.done} disabled={!canCreate||t.state!=='ready'||mutating.includes(t.id)} onChange={()=>void change({done:!t.done},t)}/>}
          <button className="inbox-message" aria-pressed={selected?.id===t.id} onClick={e=>{lastTaskButton.current=e.currentTarget;setSelected(t);setDetail(true);}}><strong>{t.title}</strong><span>{tr(t.state==='pending'?'Anlage unvollständig':t.done?'Erledigt':'Offen')}{t.due?' · '+dueDate(t.due):''}</span></button>
        </div>)}
        {next!==null&&<button disabled={busy} onClick={()=>void act(()=>load(trash,next))}>{tr('Mehr laden')}</button>}

      </section>
      <section className="panel inbox-reading" ref={readingPane} tabIndex={-1} aria-label={tr('Aufgabendetails')}>
        {selected&&<button className="li-mobile-back" onClick={()=>setDetail(false)}><ArrowLeft size={16}/>{tr('Zur Aufgabenliste')}</button>}
        {selected?<><h2>{selected.title}</h2><p role="status">{tr(selected.trashed?'Im Papierkorb':selected.state==='pending'?'Anlage unvollständig':selected.done?'Erledigt':'Offen')}</p>
          {selected.source_id&&<p className="li-notice">{tr('Aus einer Mail erstellt. Der Text ist eine Kopie.')} <a href={'/?app=inbox&mail='+selected.source_id}>{tr('Originalmail öffnen')}</a></p>}
          {selected.due&&<p>{tr('Fällig am')}: {dueDate(selected.due)}</p>}
          {selected.state==='pending'&&<p>{tr('Die Anlage wurde noch nicht abgeschlossen. Wiederhole den ursprünglichen Speichervorgang mit unveränderten Eingaben. Die Kennung bleibt reserviert.')}</p>}
          {bodyError?<p className="error" role="alert">{tr(bodyError)} <button onClick={()=>setReload(v=>v+1)}>{tr('Erneut laden')}</button></p>:reading||selected.state==='ready'&&!hasBody?<p role="status">{tr('Aufgabeninhalt wird geladen …')}</p>:selected.state==='ready'&&<div className="inbox-body">{cache.current.get(selected.id+':'+selected.revision)||tr('Ohne weiteren Inhalt.')}</div>}
          {selected.state==='ready'&&!selected.trashed&&<section className="li-task-automation-start"><div><h3><Workflow size={17}/>{tr('Von Lumen begleiten lassen')}</h3><p className="muted">{tr('Einmal einrichten. Danach arbeitet Lumen nach deinem Zeitplan.')}</p></div><button disabled={!canCreate||busy||reading||!hasBody||!!bodyError} onClick={()=>{setTemplate('');setAutomating(true);}}>{tr('Automatisieren')}</button></section>}
          <div className="inline-actions">{selected.state==='ready'&&!selected.trashed&&<button disabled={!canCreate||busy||reading||!hasBody||!!bodyError} onClick={()=>{setEditingId(selected.id);setEditingRevision(selected.revision);setDraft({operation_id:crypto.randomUUID(),title:selected.title,body,due:selected.due||'',source_id:selected.source_id});setCreating(true);}}>{tr('Bearbeiten')}</button>}{selected.state==='ready'&&!selected.trashed&&<button disabled={!canCreate||busy||mutating.includes(selected.id)} onClick={()=>void change({done:!selected.done})}>{tr(selected.done?'Als offen markieren':'Als erledigt markieren')}</button>}
            <button disabled={!canCreate||busy||mutating.includes(selected.id)} onClick={()=>{if(selected.trashed||confirm(tr('Diese Aufgabe in den Papierkorb verschieben? Inhalt und Fälligkeit bleiben erhalten.')))void change({trashed:!selected.trashed});}}>{tr(selected.trashed?'Wiederherstellen':'In den Papierkorb')}</button>{selected.trashed&&<button disabled={!canCreate||busy||mutating.includes(selected.id)} onClick={()=>void act(()=>purge.ask({ids:[selected.id]}))}>{tr('Endgültig löschen')}</button>}</div>
          {selected.state==='ready'&&!selected.trashed&&<InChat kind="inbox_task" id={selected.id} title={selected.title}/>}
          <p className="muted">{tr('Aufgaben im Papierkorb bleiben erhalten und lassen sich wiederherstellen. Wiederherstellen führt nichts aus.')}</p>
        </>:<Empty icon={ListTodo} title={tr('Eine Aufgabe auswählen')} text={tr('Hier findest du Inhalt, Fälligkeit und Status deiner persönlichen Aufgabe.')}/>}</section>
    </div>}
    {purge.dialog}
  </section>;
}
