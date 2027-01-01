import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,Bell,CalendarDays,Link,Play,Plus,Trash2,Undo2,Wrench,Workflow,X} from 'lucide-react';
import {api,states,stepLabel,waitingTurn,type Task} from './api';
import {presentationLink} from './app-routes';
import {ProviderNote,Shortened} from './conversations';
import {Answer} from './answer';
import {tr,locale} from './i18n';
import { InChat } from "./chat-links";
import type {Project} from './project-collections';
import {usePurge} from './purge';
import './project-tasks.css';

type Action={id:string;title:string;kind:'tool'|'automation';revision:number;description?:string;available?:boolean};
export type ProjectTask={id:string;project_id:string;title:string;notes:string;done:boolean;due:string|null;archived:boolean;revision:number;
  origin?:{id:string|null;available:boolean;finding?:number;proposal_kind?:string};code_entry_id:string|null;code_revision:number|null;action:(Partial<Action>&{available:boolean})|null;reminder_revision?:number;
  reminder:{due:string;phone:boolean;revision?:number}|null;last_action:{kind:'flow'|'task';id:string;entry_id:string}|null};
type Run={kind:'flow'|'task';run:{step_task?:Task;id:string;state:string;revision:number;result?:string;error?:string;cursor?:number;
  value?:{redacted?:boolean;text:string;plan:{version:number;nodes:{id:string;title:string}[]};steps:{state:string;output:string;error:string;waiting?:string|null;shortened?:boolean}[]}}};
type Preview={title:string;kind:string;labels:string[];input:string};
const body=(t:ProjectTask)=>({revision:t.revision,title:t.title,notes:t.notes,done:t.done,due:t.due,code_entry_id:t.code_entry_id,code_revision:t.code_revision});
const localTime=(v?:string)=>v?new Date(Date.parse(v)-new Date(v).getTimezoneOffset()*60000).toISOString().slice(0,16):'';
const stamp=(s:string)=>new Date(s).toLocaleString(locale(),{dateStyle:'short',timeStyle:'short'});
const terminal=(s:string)=>['completed','cancelled','failed','interrupted'].includes(s);

export function ProjectTasks({project,initialTask,onDirty,changed}:{project:Project;initialTask?:string;onDirty:(v:boolean)=>void;changed:()=>void}){
  const [items,setItems]=useState<ProjectTask[]>([]),[draft,setDraft]=useState<ProjectTask|null>(null),[title,setTitle]=useState('');
  const [trash,setTrash]=useState(false),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [reminderDue,setReminderDue]=useState(''),[phone,setPhone]=useState(false),[customReminder,setCustomReminder]=useState(false);
  const [notice,setNotice]=useState<{text:string;undo?:ProjectTask}|null>(null),[result,setResult]=useState<Run|null>(null);
  const [picking,setPicking]=useState(false),[choices,setChoices]=useState<Action[]>([]),[next,setNext]=useState<number|null>(null),[kind,setKind]=useState('tool');
  const [review,setReview]=useState<{mode:'start'|'approve';preview:Preview}|null>(null);
  const dialog=useRef<HTMLDialogElement>(null),picker=useRef<HTMLDialogElement>(null),pending=useRef(false),alive=useRef(true),intent=useRef({signature:'',key:''});
  const [reload,setReload]=useState(0);
  const purge=usePurge('project-tasks',()=>{setReload(n=>n+1);changed();});
  const base='/project-collections/'+project.id+'/tasks';
  const forGood=(target:{all:true}|{ids:string[]})=>void action(()=>purge.ask(target,{project:project.id}));
  const saved=items.find(t=>t.id===draft?.id),editable=project.role!=='reader'&&!project.archived&&!draft?.archived;
  const fieldsDirty=!!draft&&!!saved&&JSON.stringify(body(draft))!==JSON.stringify(body(saved));
  const reminderDirty=!!draft&&(reminderDue!==localTime(saved?.reminder?.due)||phone!==(saved?.reminder?.phone??false));
  const dirty=fieldsDirty||reminderDirty;

  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{onDirty(dirty);return()=>onDirty(false);},[dirty,onDirty]);
  useEffect(()=>{const warn=(e:BeforeUnloadEvent)=>{if(dirty){e.preventDefault();e.returnValue='';}};window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn);},[dirty]);
  useEffect(()=>{if(picking&&!picker.current?.open)picker.current?.showModal();if(!picking)picker.current?.close();},[picking]);
  useEffect(()=>{if(review&&!dialog.current?.open)dialog.current?.showModal();if(!review)dialog.current?.close();},[review]);

  function select(t:ProjectTask|null,force=false){
    if(!force&&dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen?')))return;
    setDraft(t);setReminderDue(localTime(t?.reminder?.due));setPhone(t?.reminder?.phone??false);setCustomReminder(!!t?.reminder);setResult(null);setError('');
  }
  function replace(t:ProjectTask){setItems(old=>[...old.filter(i=>i.id!==t.id),t].filter(i=>i.archived===trash));if(draft?.id===t.id)select(t,true);changed();}
  async function action(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}finally{pending.current=false;if(alive.current)setBusy(false);}}
  useEffect(()=>{
    const c=new AbortController();setLoading(true);setDraft(null);setError('');
    void api<{items:ProjectTask[]}>(base+'?trashed='+trash,undefined,undefined,c.signal).then(r=>{
      if(c.signal.aborted)return;setItems(r.items);
      const selected=r.items.find(t=>t.id===initialTask)||(matchMedia('(min-width:761px)').matches?r.items[0]:undefined);
      if(selected){setDraft(selected);setReminderDue(localTime(selected.reminder?.due));setPhone(selected.reminder?.phone??false);setCustomReminder(!!selected.reminder);}
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setLoading(false);});
    return()=>c.abort();
  },[base,trash,initialTask,reload]);

  useEffect(()=>{
    if(!draft?.last_action||!draft.action?.available)return;
    const c=new AbortController();let timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{
      try{
        if(!pending.current&&!document.hidden){
          let r=await api<Run>(base+'/'+draft.id+'/action',undefined,undefined,c.signal);
          if(c.signal.aborted)return;
          if(r.kind==='flow'&&r.run.value?.plan.version===2&&r.run.state==='running')r=await api<Run>(base+'/'+draft.id+'/action/advance',{revision:r.run.revision,action:'next'},undefined,c.signal);
          if(!c.signal.aborted){setResult(r);if(terminal(r.run.state))return;}
        }
      }catch(e){if(!c.signal.aborted){setResult(null);setError((e as Error).message);}return;}
      if(!c.signal.aborted)timer=setTimeout(()=>void poll(),1800);
    };
    void poll();return()=>{c.abort();clearTimeout(timer);};
  },[base,draft?.id,draft?.last_action?.id,draft?.action?.available,result?.run.state]);

  async function save(t=draft){
    if(!t)return;
    let value=t;
    if(editable&&JSON.stringify(body(t))!==JSON.stringify(body(saved!)))value=await api<ProjectTask>(base+'/'+t.id,body(t),'PUT');
    if(reminderDirty&&!value.done&&!value.archived){
      try{value=await api<ProjectTask>(base+'/'+t.id+'/reminder',{
        revision:value.revision,reminder_revision:value.reminder_revision??value.reminder?.revision??0,due:reminderDue?new Date(reminderDue).toISOString():null,phone},'PUT');}
      catch(e){if(alive.current){setItems(old=>old.map(i=>i.id===value.id?value:i));setDraft(value);}throw Error(tr('Aufgabentext gespeichert; Erinnerung konnte nicht gespeichert werden.')+' '+(e as Error).message);}
    }
    if(alive.current){replace(value);setNotice({text:tr('Aufgabe gespeichert.')});}
    return value;
  }
  async function create(){
    if(!title.trim())return;
    if(dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen?')))return;
    const t=await api<ProjectTask>(base,{id:crypto.randomUUID(),title:title.trim()});
    if(alive.current){setTitle('');setItems(old=>[...old,t]);select(t,true);changed();}
  }
  async function toggle(t:ProjectTask){
    const oldDraft=draft,next={...(draft?.id===t.id?draft:t),done:!t.done};
    setItems(old=>old.map(i=>i.id===t.id?{...i,done:next.done}:i));if(draft?.id===t.id)setDraft(next);
    try{const value=await api<ProjectTask>(base+'/'+t.id,body(next),'PUT');
      if(alive.current){replace(value);setNotice({text:tr(value.done?'Aufgabe erledigt.':'Aufgabe wieder geöffnet.')});}}
    catch(e){if(alive.current){setItems(old=>old.map(i=>i.id===t.id?t:i));if(oldDraft?.id===t.id)setDraft(oldDraft);}throw e;}
  }
  async function archive(t:ProjectTask,archived:boolean){
    if(dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen?')))return;
    const value=await api<ProjectTask>(base+'/'+t.id+'/archive',{revision:t.revision,archived},'PATCH');
    if(alive.current){setItems(old=>old.filter(i=>i.id!==t.id));if(draft?.id===t.id)select(null,true);setNotice({text:tr(archived?'Aufgabe in den Papierkorb verschoben.':'Aufgabe wiederhergestellt.'),undo:archived?value:undefined});changed();}
  }
  async function loadChoices(offset=0){
    const r=await api<{items:Action[];next:number|null}>(base+'/actions?offset='+offset);
    if(alive.current){setChoices(old=>offset?[...old,...r.items]:r.items);setNext(r.next);setPicking(true);}
  }
  async function link(a:Action|null){
    if(!draft)return;
    const value=await api<ProjectTask>(base+'/'+draft.id,{...body(draft),code_entry_id:a?.id??null,code_revision:a?.revision??null},'PUT');
    if(alive.current){replace(value);setPicking(false);setNotice({text:tr(a?'Code-Aktion verknüpft. Es wurde nichts gestartet.':'Verknüpfung entfernt. Die Code-Aktion bleibt erhalten.')});}
  }
  async function preview(mode:'start'|'approve'){
    if(!draft||dirty)return;
    const value=await api<Preview>(base+'/'+draft.id+'/action/preview');
    if(alive.current)setReview({mode,preview:value});
  }
  async function start(){
    if(!draft||!review)return;
    const signature=JSON.stringify({id:draft.id,revision:draft.revision,action:draft.code_entry_id});
    if(intent.current.signature!==signature)intent.current={signature,key:crypto.randomUUID()};
    const value=review.mode==='approve'?await api<Run>(base+'/'+draft.id+'/action/advance',{revision:result!.run.revision,action:'approve'}):await api<Run>(base+'/'+draft.id+'/action',{revision:draft.revision,request_id:intent.current.key});
    if(alive.current){
      setReview(null);setResult(value);
      const fresh=await api<ProjectTask>(base+'/'+draft.id);
      if(alive.current){replace(fresh);setResult(value);intent.current={signature:'',key:''};}
    }
  }
  async function advance(command:string){
    if(!draft||!result)return;
    const value=await api<Run>(base+'/'+draft.id+'/action/advance',{revision:result.run.revision,action:command});
    if(alive.current)setResult(value);
  }
  const patch=(value:Partial<ProjectTask>)=>setDraft(t=>t?{...t,...value}:t);
  const askTrash=()=>{if(!dirty||confirm(tr('Ungespeicherte Änderungen verwerfen?'))){setResult(null);setTrash(!trash);}};
  function rows(values:ProjectTask[]){return values.map(t=><div className={'lpt-row'+(draft?.id===t.id?' selected':'')+(t.done?' done':'')} key={t.id}>
    <label className="lpt-check-hit"><input type="checkbox" checked={t.done} disabled={busy||trash||project.role==='reader'||project.archived} aria-label={t.title+' · '+tr(t.done?'Wieder öffnen':'Erledigen')} onChange={()=>void action(()=>toggle(t))}/></label>
    <button className="lpt-row-body" aria-current={draft?.id===t.id?'true':undefined} onClick={()=>select(t)} disabled={busy}><strong>{t.title}</strong>{t.notes&&<span className="lpt-note-preview">{t.notes.split('\n')[0]}</span>}
      <span className="lpt-metadata">{!t.done&&t.due&&<span><CalendarDays size={14}/>{new Date(t.due+'T12:00:00').toLocaleDateString(locale())}</span>}{!t.done&&t.reminder&&<span><Bell size={14}/>{stamp(t.reminder.due)}</span>}{t.action&&<span>{t.action.kind==='automation'?<Workflow size={14}/>:<Wrench size={14}/>} {tr(t.action.kind==='automation'?'Automation':'Werkzeug')}</span>}{t.done&&<span>{tr('Erledigt')}</span>}</span>
    </button></div>);}

  return <section className={'lpt'+(draft?' has-selection':'')} aria-label={tr('Projektaufgaben')}>
    {error&&<div role="alert" className="error lpt-error"><span>{tr(error)}</span><button disabled={busy} onClick={()=>void action(async()=>{if(dirty&&!confirm(tr('Ungespeicherte Änderungen verwerfen?')))return;if(draft){const value=await api<ProjectTask>(base+'/'+draft.id);replace(value);}else{const value=await api<{items:ProjectTask[]}>(base+'?trashed='+trash);setItems(value.items);}setError('');})}>{tr('Aktuelle Fassung laden')}</button></div>}
    <div className="lpt-layout">
      <section className="lpt-list" aria-label={tr(trash?'Aufgabenpapierkorb':'Aufgabenliste')}>
        <header className="lpt-list-head"><h2>{tr(trash?'Aufgabenpapierkorb':'Was zu tun ist')}</h2><span>{items.filter(t=>t.done).length} / {items.length} {tr('erledigt')}</span></header>
        {!trash&&project.role!=='reader'&&!project.archived&&<form className="lpt-create" onSubmit={e=>{e.preventDefault();void action(create);}}><input aria-label={tr('Neue Aufgabe')} placeholder={tr('Neue Aufgabe …')} value={title} maxLength={160} disabled={busy} onChange={e=>setTitle(e.target.value)}/><button disabled={busy||!title.trim()}><Plus size={17}/>{tr('Hinzufügen')}</button></form>}
        {loading?<p role="status" className="muted">{tr('Aufgaben werden geladen …')}</p>:<>{!trash&&<p className="lpt-group-label">{tr('Offen')} · {items.filter(t=>!t.done).length}</p>}{rows(items.filter(t=>trash||!t.done))}{!items.length&&<p className="muted lpt-empty">{tr(trash?'Der Aufgabenpapierkorb ist leer.':'Noch keine Aufgaben. Ein Titel genügt für den Anfang.')}</p>}{!trash&&items.some(t=>t.done)&&<details className="lpt-completed" open><summary>{tr('Erledigt')} · {items.filter(t=>t.done).length}</summary>{rows(items.filter(t=>t.done))}</details>}</>}
        {trash&&project.role==='manager'&&items.length>0&&<button className="lpt-trash-switch" disabled={busy} onClick={()=>forGood({all:true})}><Trash2 size={16}/> {tr('Papierkorb leeren')}</button>}
        <button className="lpt-trash-switch" disabled={busy} onClick={askTrash}>{trash?<ArrowLeft size={16}/>:<Trash2 size={16}/>} {tr(trash?'Zur Aufgabenliste':'Papierkorb')}</button>
      </section>
      {draft&&<aside className="lpt-detail" aria-label={tr('Aufgabe bearbeiten')}>
        <header><span>{tr(trash?'Im Papierkorb':draft.origin?.proposal_kind==='milestone'?'Meilenstein':draft.origin?.proposal_kind==='reminder'?'Erinnerung':'Aufgabe')}</span><button className="lpt-back" disabled={busy} onClick={()=>select(null)}><ArrowLeft size={16}/>{tr('Zur Liste')}</button><button className="lpt-close" aria-label={tr('Aufgabendetails schließen')} disabled={busy} onClick={()=>select(null)}><X size={17}/></button></header>
        <label className="lpt-title"><span className="sr-only">{tr('Titel')}</span><textarea rows={2} maxLength={160} value={draft.title} disabled={!editable||busy} onChange={e=>patch({title:e.target.value})}/></label>
        {draft.origin&&<p className="muted">{draft.origin.available?<a href={draft.origin.finding?'/?app=projects&project='+project.id+'&output='+draft.origin.id+'#finding-'+draft.origin.finding:'?app=conversations&task='+draft.origin.id}>{tr(draft.origin.finding?'Ursprüngliche Erkenntnis öffnen':'Ursprünglichen Hinweis öffnen')}</a>:tr("Ursprünglicher Hinweis ist nicht mehr freigegeben.")}</p>}
        <label className="lpt-status"><input type="checkbox" checked={draft.done} disabled={!editable||busy} onChange={()=>void action(()=>toggle(draft))}/>{tr(draft.done?'Erledigt':'Als erledigt markieren')}</label>
        <label>{tr('Notiz')}<textarea rows={3} value={draft.notes} disabled={!editable||busy} maxLength={12000} onChange={e=>patch({notes:e.target.value})} placeholder={tr('Was ist zu tun?')}/></label>
        <div className="lpt-fields"><label>{tr('Fällig am · optional')}<input type="date" value={draft.due??''} disabled={!editable||busy} onChange={e=>patch({due:e.target.value||null})}/></label>
          <label>{tr('Erinnerung')}<select value={!reminderDue&&!customReminder?'none':'custom'} disabled={busy||draft.done||draft.archived||project.archived} onChange={e=>{const active=e.target.value==='custom';setCustomReminder(active);if(!active){setReminderDue('');setPhone(false);}else if(!reminderDue){const date=new Date();date.setDate(date.getDate()+1);date.setHours(9,0,0,0);setReminderDue(localTime(date.toISOString()));}}}><option value="none">{tr('Keine')}</option><option value="custom">{tr('Zeitpunkt wählen')}</option></select></label></div>
        {customReminder&&<><label>{tr('Datum und Uhrzeit')}<input type="datetime-local" value={reminderDue} disabled={busy||draft.done||draft.archived||project.archived} onChange={e=>setReminderDue(e.target.value)}/></label><label className="lpt-phone"><input type="checkbox" checked={phone} disabled={busy||draft.done||draft.archived||project.archived} onChange={e=>setPhone(e.target.checked)}/><span>{tr('Auch auf dem Handy benachrichtigen')}<small>{tr('Unter „Mitteilungen“ erscheint sie immer.')}</small></span></label></>}
        <section className="lpt-code"><header><span>{tr('Code-Aktion · optional')}</span>{draft.action&&editable&&<button disabled={busy||dirty} onClick={()=>void action(()=>loadChoices())}>{tr('Ändern')}</button>}</header>
          {draft.action?<><div className="lpt-linked">{draft.action.kind==='automation'?<Workflow size={20}/>:<Wrench size={20}/>}<span><strong>{draft.action.title||tr('Aktion nicht verfügbar')}</strong><small>{tr(draft.action.kind==='automation'?'Automation aus Lumen Code':'Werkzeug aus Lumen Code')}</small></span></div>
            {!draft.action.available&&<p className="muted">{tr('Aktion geändert oder nicht mehr freigegeben. Verknüpfung prüfen.')}</p>}<p className="lpt-caption">{tr('Eingabe: Aufgabentext und Projektbezug. Die Aktion behält ihre eigenen Quellen und Freigaben.')}</p>
            <button className="lpt-run" disabled={busy||dirty||!editable||!draft.action.available||!!result&&!terminal(result.run.state)} onClick={()=>void action(()=>preview('start'))}><Play size={16}/>{tr(draft.action.kind==='automation'?'Automation starten':'Werkzeug starten')}</button>
            {result&&<section className="lpt-result"><p role="status">{tr(waitingTurn(result.run)?'Wartet auf Erlaubnis':states[result.run.state]||result.run.state)} · {tr(draft.done?'Aufgabe erledigt':'Aufgabe weiterhin offen')}{waitingTurn(result.run)&&<> · <a href={presentationLink('/?app=conversations&task='+waitingTurn(result.run))}>{tr('Ansehen und erlauben')}</a></>}</p><ProviderNote task={(result.run.step_task??result.run) as unknown as Task}/>{result.kind==='flow'&&result.run.state==='waiting_approval'&&<><p>{result.run.value?.plan.nodes[result.run.cursor??0]?.title}</p><button disabled={busy} onClick={()=>void action(()=>preview('approve'))}>{tr('Schritt prüfen und erlauben')}</button></>}{result.kind==='flow'&&['paused','failed'].includes(result.run.state)&&<button disabled={busy} onClick={()=>void action(()=>advance('resume'))}>{tr('Fortsetzen')}</button>}{result.kind==='flow'&&!['completed','cancelled'].includes(result.run.state)&&<button disabled={busy} onClick={()=>void action(()=>advance('cancel'))}>{tr('Durchlauf abbrechen')}</button>}
              {(result.run.result||result.run.value?.text||result.run.error)&&<details><summary>{tr('Ergebnis ansehen')}</summary>{result.run.value?.redacted?<p>{tr('Ergebnis nicht mehr freigegeben.')}</p>:<><Answer text={result.run.result||result.run.value?.text||tr(result.run.error)}/><Shortened task={{state:result.run.state,engine_trace:{shortened:result.run.value?.steps?.some(step=>step.shortened)}}}/></>}</details>}</section>}
            {editable&&<button className="lpt-unlink" disabled={busy||dirty} onClick={()=>void action(()=>link(null))}>{tr('Verknüpfung entfernen')}</button>}</>:<><button disabled={!editable||busy||dirty} onClick={()=>void action(()=>loadChoices())}><Link size={16}/>{tr('Werkzeug oder Automation verknüpfen')}</button><p className="lpt-caption">{tr('Die Aufgabe funktioniert auch ohne Code-Aktion.')}</p></>}
        </section>
        {!trash&&<InChat kind="project_task" id={draft.id} title={draft.title}/>}
        <footer className="lpt-footer"><span>{tr(dirty?'Ungespeicherte Änderungen':'Im Projekt gespeichert')}</span>{dirty&&<button className="primary" disabled={busy||!draft.title.trim()} onClick={()=>void action(async()=>{await save();})}>{tr('Speichern')}</button>}{editable&&<button disabled={busy} onClick={()=>void action(()=>archive(saved??draft,true))}><Trash2 size={16}/>{tr('In Papierkorb')}</button>}{trash&&project.role!=='reader'&&!project.archived&&<button disabled={busy} onClick={()=>void action(()=>archive(draft,false))}><Undo2 size={16}/>{tr('Wiederherstellen')}</button>}{trash&&project.role==='manager'&&<button disabled={busy} onClick={()=>forGood({ids:[draft.id]})}><Trash2 size={16}/>{tr('Endgültig löschen')}</button>}</footer>
      </aside>}
    </div>
    {notice&&<div className="lpt-notice" role="status"><span>{notice.text}</span>{notice.undo&&<button disabled={busy} onClick={()=>void action(async()=>{const t=notice.undo!;await api(base+'/'+t.id+'/archive',{revision:t.revision,archived:false},'PATCH');const r=await api<{items:ProjectTask[]}>(base+'?trashed='+trash);if(alive.current){setItems(r.items);setNotice({text:tr('Aufgabe wiederhergestellt.')});changed();}})}>{tr('Zurücknehmen')}</button>}</div>}
    {purge.dialog}
    <dialog ref={picker} className="lpt-dialog" aria-labelledby="lpt-picker-title" onCancel={e=>{if(busy)e.preventDefault();else setPicking(false);}}><header><h3 id="lpt-picker-title">{tr('Code-Aktion verknüpfen')}</h3><button disabled={busy} aria-label={tr('Schließen')} onClick={()=>setPicking(false)}><X size={18}/></button></header><nav aria-label={tr('Code-Aktionsart')}>{[['tool','Werkzeuge'],['automation','Automationen']].map(([key,label])=><button key={key} aria-pressed={kind===key} onClick={()=>setKind(key)}>{tr(label)}</button>)}</nav>{choices.filter(a=>a.kind===kind).map(a=><button className="lpt-choice" key={a.id} disabled={busy} onClick={()=>void action(()=>link(a))}>{a.kind==='tool'?<Wrench size={19}/>:<Workflow size={19}/>}<span><strong>{a.title}</strong><small>{a.description}</small></span></button>)}{!choices.some(a=>a.kind===kind)&&<p className="muted">{tr('Keine passenden Code-Aktionen vorhanden.')}</p>}{next!==null&&<button disabled={busy} onClick={()=>void action(()=>loadChoices(next))}>{tr('Weitere Aktionen')}</button>}<p className="lpt-caption">{tr('Verknüpfen startet nichts. Bestehende Freigaben gelten weiterhin.')}</p>{error&&<p className="error" role="alert">{tr(error)}</p>}</dialog>
    <dialog ref={dialog} className="lpt-dialog" aria-labelledby="lpt-review-title" onCancel={e=>{if(busy)e.preventDefault();else setReview(null);}}>{review&&<><header><h3 id="lpt-review-title">{tr(review.mode==='start'?'Code-Aktion starten':'Schritt erlauben')}</h3><button disabled={busy} aria-label={tr('Schließen')} onClick={()=>setReview(null)}><X size={18}/></button></header><h4>{review.preview.title}</h4><p>{tr('Die ausgewählten Quellen und Aktionen gelten für diesen Durchlauf. Der Aufgabenstatus bleibt unverändert.')}</p><ol>{review.preview.labels.map((label,i)=><li key={i}>{stepLabel(label)}</li>)}</ol><details><summary>{tr('Aufgabeneingabe')}</summary><p className="lpt-pre">{review.preview.input}</p></details>{error&&<p className="error" role="alert">{tr(error)}</p>}<footer><button disabled={busy} onClick={()=>setReview(null)}>{tr('Abbrechen')}</button><button className="primary" disabled={busy} onClick={()=>void action(start)}><Play size={16}/>{tr(review.mode==='start'?'Ausführen':'Schritt erlauben')}</button></footer></>}</dialog>
  </section>;
}
