import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {WatchMCPSources,type MCPSource} from './project-watch-mcp';

export type ExternalSource = {kind:'inbox';account_id:string;folder:string} | {kind:'calendar';calendar_id:string;start:string;end:string} | {kind:'inbox_task';task_id:string} | MCPSource;
export const sourceKey=(source:ExternalSource)=>JSON.stringify(Object.entries(source).sort(([a],[b])=>a.localeCompare(b)));

export function WatchExternalSources({projectId,value,change}:{projectId?:string;value:ExternalSource[];change:(value:ExternalSource[])=>void}){
  const [accounts,setAccounts]=useState<{id:string;title:string}[]>([]),[calendars,setCalendars]=useState<{id:string;title:string}[]>([]);
  const [account,setAccount]=useState(''),[folders,setFolders]=useState<{id:string;name:string}[]>([]),[folder,setFolder]=useState('');
  const [calendar,setCalendar]=useState(''),[start,setStart]=useState(()=>new Date().toISOString().slice(0,10)),[end,setEnd]=useState(()=>new Date(Date.now()+30*86400000).toISOString().slice(0,10));
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[opened,setOpened]=useState(false);
  const route=(kind:string,fallback:string,query='')=>projectId?`/projects/${projectId}/watch/source-options?kind=${kind}${query}`:fallback;
  const [tasksOpen,setTasksOpen]=useState(false),[tasks,setTasks]=useState<{id:string;title:string;done:boolean}[]>([]),[tasksNext,setTasksNext]=useState<number|null>(null);
  const [tasksBusy,setTasksBusy]=useState(false);
  async function loadTasks(offset=0){setTasksBusy(true);try{const page=await api<{items:typeof tasks;next:number|null}>(route('tasks','/inbox/tasks?offset='+offset,'&offset='+offset));setTasks(old=>offset?[...old,...page.items]:page.items);setTasksNext(page.next);}catch(e){setError((e as Error).message);}finally{setTasksBusy(false)}}
  useEffect(()=>{if(tasksOpen)void loadTasks();},[tasksOpen]);
  useEffect(()=>{
    if(!opened)return;
    const c=new AbortController();
    void Promise.all([api<typeof accounts>(route('accounts','/inbox/accounts'),undefined,undefined,c.signal),api<({id:string;title:string;role:string;archived:boolean})[]>(route('calendars','/calendar/local'),undefined,undefined,c.signal)])
      .then(([a,b])=>{if(!c.signal.aborted){setAccounts(a);setCalendars(b.filter(x=>x.role!=='invited'&&!x.archived));}})
      .catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[opened,projectId]);
  useEffect(()=>{
    setFolders([]);setFolder('');if(!account){setBusy(false);return;}
    const c=new AbortController();setBusy(true);setError('');
    void api<{folders:typeof folders}>(route('folders','/inbox/accounts/'+account+'/folders','&account_id='+account),undefined,undefined,c.signal)
      .then(v=>{if(!c.signal.aborted)setFolders(v.folders);}).catch(e=>{if(!c.signal.aborted)setError(e.message);})
      .finally(()=>{if(!c.signal.aborted)setBusy(false);});return()=>c.abort();
  },[account]);
  function add(source:ExternalSource){if(source.kind==='calendar')change([...value.filter(v=>v.kind!=='calendar'||v.calendar_id!==source.calendar_id),source]);else if(!value.some(v=>sourceKey(v)===sourceKey(source)))change([...value,source]);}
  const validRange=!!start&&!!end&&Date.parse(end)>Date.parse(start)&&Date.parse(end)-Date.parse(start)<=90*86400000;
  return <><details className="watch-external" onToggle={event=>setOpened(event.currentTarget.open)}><summary>{tr('Inbox und Kalender einbeziehen')}</summary>
    <p>{tr('Nur die gewählten Inhalte werden im Beobachtungsauftrag an dein eingerichtetes Modell übergeben. Lumen sendet keine Mail und ändert keine Termine.')}</p>
    {value.filter((source):source is Exclude<ExternalSource,MCPSource>=>source.kind!=='mcp').map(source=><div className="watch-actions" key={sourceKey(source)}><span>{source.kind==='inbox'?`${accounts.find(a=>a.id===source.account_id)?.title||tr('Konto nicht verfügbar')} · ${source.folder} · ${tr('5 aktuelle Nachrichten')}`:source.kind==='inbox_task'?`${tr('Aufgabe')} · ${tasks.find(t=>t.id===source.task_id)?.title||tr('Ausgewählte Aufgabe')}`:`${calendars.find(c=>c.id===source.calendar_id)?.title||tr('Kalender nicht verfügbar')} · ${source.start} – ${source.end}`}</span><button type="button" onClick={()=>change(value.filter(v=>v!==source))}>{tr('Entfernen')}</button></div>)}
    <div className="watch-clock">
      <label>{tr('Mailkonto')}<select value={account} onChange={e=>setAccount(e.target.value)}><option value="">{tr('Bitte auswählen')}</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.title}</option>)}</select></label>
      <label>{tr('Mailordner')}<select value={folder} disabled={!account||busy} onChange={e=>setFolder(e.target.value)}><option value="">{tr(busy?'Wird geladen …':'Bitte auswählen')}</option>{folders.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}</select></label>
      <button type="button" disabled={!account||!folder||busy} onClick={()=>add({kind:'inbox',account_id:account,folder})}>{tr('Mailordner hinzufügen')}</button>
    </div>
    <div className="watch-clock">
      <label>{tr('Kalender')}<select value={calendar} onChange={e=>setCalendar(e.target.value)}><option value="">{tr('Bitte auswählen')}</option>{calendars.map(c=><option key={c.id} value={c.id}>{c.title}</option>)}</select></label>
      <label>{tr('Von')}<input type="date" value={start} onChange={e=>setStart(e.target.value)}/></label>
      <label>{tr('Bis (ausschließlich)')}<input type="date" value={end} onChange={e=>setEnd(e.target.value)}/></label>
      <button type="button" disabled={!calendar||!validRange} onClick={()=>add({kind:'calendar',calendar_id:calendar,start,end})}>{tr('Kalenderzeitraum hinzufügen')}</button>
    </div><small>{tr('Höchstens 90 Tage pro Kalenderzeitraum.')}</small>
  </details>
    <details className="watch-external" onToggle={event=>setTasksOpen(event.currentTarget.open)}><summary>{tr('Aufgaben einbeziehen')}</summary>
      {tasks.map(task=><label className="watch-check" key={task.id}><input type="checkbox" checked={value.some(source=>source.kind==='inbox_task'&&source.task_id===task.id)} onChange={event=>event.target.checked?add({kind:'inbox_task',task_id:task.id}):change(value.filter(source=>source.kind!=='inbox_task'||source.task_id!==task.id))}/><span>{task.title}{task.done?' · '+tr('Erledigt'):''}</span></label>)}
      {tasksBusy&&<p role="status">{tr('Aufgaben werden geladen …')}</p>}{tasksOpen&&!tasksBusy&&!tasks.length&&<p className="muted">{tr('Keine Aufgaben gefunden.')}</p>}{tasksNext!==null&&<button type="button" disabled={tasksBusy} onClick={()=>void loadTasks(tasksNext)}>{tr('Weitere Aufgaben')}</button>}
    </details>
    {error&&<p role="alert" className="error">{error}</p>}
    {projectId&&<WatchMCPSources projectId={projectId} value={value.filter((s):s is MCPSource=>s.kind==='mcp')} change={items=>change([...value.filter(s=>s.kind!=='mcp'),...items])}/>}
  </>;
}
