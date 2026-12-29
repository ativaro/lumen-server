import {useEffect,useId,useRef,useState} from 'react';
import {ChevronDown,ChevronRight,Files,FolderKanban,GitCompareArrows,ListTodo,MessagesSquare,Plus,Text,X} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {calendarDateTime} from './calendar-month';
import {contentNames,contentPhrase,contentTitle,contentValid,dueWindow,type ContentBlock,type ContentItem,type ContentKind,type ContentPreview} from './code-content';
import './code-content-editor.css';

const icons={inbox_tasks:ListTodo,tasks:ListTodo,conversations:MessagesSquare,sources:Files,changes:GitCompareArrows,text:Text};
const helps={inbox_tasks:'Aktuelle Aufgaben aus Lumen Inbox',tasks:'Offene, fällige oder einzelne Aufgaben',conversations:'Ein Gespräch oder nur neue Beiträge',sources:'Dateien, Notizen und Webadressen auswählen',changes:'Was seit dem letzten Lauf neu ist',text:'Eine feste Eingabe mitgeben'};
type Page={items:ContentItem[];next_offset:number|null};
type Selection={block:ContentBlock|null;project_id:string|null;index:number;planKey:string};
export function ContentEditor({value,change,disabled,entryId,revision,summary,planKey,timezone,dirty,expanded}:{expanded?:boolean;value:ContentBlock[];change:(blocks:ContentBlock[])=>void;disabled:boolean;entryId?:string;revision?:number;summary:(labels:string[])=>void;planKey:string;timezone:string;dirty:boolean}){
 const [search,setSearch]=useState('');
 const [selection,setSelection]=useState<Selection|null>(null),[contexts,setContexts]=useState(false),[projects,setProjects]=useState<ContentItem[]>([]),[projectOffset,setProjectOffset]=useState<number|null>(null),[projectBusy,setProjectBusy]=useState(false);
 const [rows,setRows]=useState<ContentItem[]>([]),[offset,setOffset]=useState<number|null>(null),[loading,setLoading]=useState(false),[checking,setChecking]=useState(false),[error,setError]=useState(''),[storedPreview,setPreview]=useState<(ContentPreview&{stamp:string})|null>(null),[previewError,setPreviewError]=useState(''),[previewing,setPreviewing]=useState(false),[retry,setRetry]=useState(0);
 const id=useId(),focus=useRef<HTMLButtonElement|null>(null),catalog=useRef<AbortController|null>(null),applying=useRef<AbortController|null>(null),sequence=useRef(0),selected=useRef(selection),summaryRef=useRef(summary);selected.current=selection;summaryRef.current=summary;
 const projectController=useRef<AbortController|null>(null);
 const stamp=JSON.stringify({value,timezone,entryId,revision,dirty});
 const latestPlan=useRef(planKey);latestPlan.current=planKey;
 const preview=storedPreview?.stamp===stamp?storedPreview:null;
 useEffect(()=>{if(disabled){applying.current?.abort();setSelection(null);}},[disabled]);
 useEffect(()=>()=>{catalog.current?.abort();applying.current?.abort();projectController.current?.abort();},[]);
 useEffect(()=>{
  const c=new AbortController();setPreview(null);setPreviewError('');
  if(!value.length){setPreviewing(false);summaryRef.current([]);return()=>c.abort();}
  setPreviewing(true);
  const timer=setTimeout(()=>void api<ContentPreview>('/code-library/content/preview',{blocks:value,timezone,...(entryId&&!dirty?{entry_id:entryId,revision}:{})},'POST',c.signal).then(data=>{if(c.signal.aborted)return;setPreview({...data,stamp});summaryRef.current(value.map((b,i)=>contentPhrase(b,data.groups[i],tr)+(b.project_id?' '+tr('aus dem Projekt')+' „'+(data.projects[b.project_id]?.title||tr('Lumen-Projekt'))+'“':'')));}).catch(e=>{if(!c.signal.aborted){setPreviewError(e.message);summaryRef.current(value.map(b=>tr(contentTitle(b))));}}).finally(()=>{if(!c.signal.aborted)setPreviewing(false);}),180);
  return()=>{clearTimeout(timer);c.abort();};
 },[stamp,retry]);
 const kind=selection?.block?.kind,pid=selection?.project_id;
 useEffect(()=>{
  setRows([]);setOffset(null);setError('');setSearch('');catalog.current?.abort();
  if(!selection||!kind||['changes','text'].includes(kind)){setLoading(false);return;}
  void load(0);
  return()=>catalog.current?.abort();
 },[kind,pid]);
 async function load(next:number){
  catalog.current?.abort();const c=new AbortController();catalog.current=c;const current=selected.current;if(!current?.block)return;
  setLoading(true);setError('');const q=new URLSearchParams({kind:current.block.kind,offset:String(next)});if(current.project_id)q.set('project_id',current.project_id);
  try{const page=await api<Page>('/code-library/content/catalog?'+q,undefined,undefined,c.signal);if(!c.signal.aborted){setRows(old=>next?[...old,...page.items]:page.items);setOffset(page.next_offset);}}
  catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted)setLoading(false);}
 }
 async function loadProjects(next=0){
  projectController.current?.abort();const c=new AbortController();projectController.current=c;setProjectBusy(true);setError('');
  try{const page=await api<Page>('/code-library/content/catalog?kind=projects&offset='+next,undefined,undefined,c.signal);if(!c.signal.aborted){setProjects(old=>next?[...old,...page.items]:page.items);setProjectOffset(page.next_offset);}}
  catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted)setProjectBusy(false);}
 }
 function open(index=-1){++sequence.current;applying.current?.abort();setChecking(false);setContexts(false);setError('');setSelection({index,planKey,project_id:index<0?value.at(-1)?.project_id||null:value[index].project_id||null,block:index<0?null:structuredClone(value[index])});}
 useEffect(()=>{
  if(expanded===undefined)return;
  if(expanded&&value.length<=1&&!disabled)open(value.length===1?0:-1);
  else if(!expanded){++sequence.current;applying.current?.abort();setSelection(null);}
 },[expanded]);
 function close(){++sequence.current;applying.current?.abort();setChecking(false);setSelection(null);requestAnimationFrame(()=>focus.current?.focus());}
 function choose(kind:ContentKind,project=selection?.project_id||null){
  if(!selection)return;
  if(kind==='inbox_tasks')project=null;
  const block:ContentBlock=kind==='text'?{kind,text:''}:{kind,project_id:project,scope:['tasks','inbox_tasks'].includes(kind)?'open':kind==='conversations'||kind==='changes'?'new':'selected',...(['tasks','inbox_tasks'].includes(kind)||kind==='conversations'?{ids:[]}:kind==='sources'?{refs:[]}: {})};
  setSelection({...selection,project_id:project,block});setError('');
 }
 function patch(p:Partial<ContentBlock>){setSelection(s=>s?.block?{...s,block:{...s.block,...p}}:s);setError('');}
 async function apply(){
  if(!selection?.block||!contentValid(selection.block)||checking)return;
  const token=++sequence.current,c=new AbortController();applying.current=c;setChecking(true);setError('');const current=selection;
  try{await api('/code-library/content/preview',{blocks:[current.block],timezone},'POST',c.signal);if(c.signal.aborted||token!==sequence.current)return;if(latestPlan.current!==current.planKey)throw Error(tr('Der Ablauf wurde inzwischen geändert. Bitte die Inhaltsauswahl schließen und erneut öffnen.'));change(current.index<0?[...value,current.block!]:value.map((b,i)=>i===current.index?current.block!:b));close();}
  catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted)setChecking(false);}
 }
 const b=selection?.block;
 const scopes=b&&['tasks','inbox_tasks'].includes(b.kind)?[['open','Alle offenen'],['due','Frist in 7 Tagen'],['selected','Einzelne auswählen']]:b?.kind==='conversations'?[['new','Nur neue Beiträge'],['all','Ganzer Verlauf']]:[];
 const [today,nextWeek]=dueWindow(timezone);
 const inScope=b&&['tasks','inbox_tasks'].includes(b.kind)&&b.scope!=='selected'?rows.filter(r=>r.state!=='completed'&&(b.scope!=='due'||!!r.due&&(b.kind==='inbox_tasks'||r.due>=today)&&r.due<=nextWeek)):rows;
 const term=search.trim().toLocaleLowerCase();
 const filtered=term?inScope.filter(row=>row.title.toLocaleLowerCase().includes(term)):inScope;
 function checked(row:ContentItem){return b?.kind==='sources'?!!b.refs?.some(r=>r.id===row.id&&r.kind===row.kind):!!b?.ids?.includes(row.id);}
 function toggle(row:ContentItem){if(!b)return;if(b.kind==='sources')patch({refs:checked(row)?b.refs!.filter(r=>r.id!==row.id||r.kind!==row.kind):[...(b.refs||[]),{id:row.id,kind:row.kind as 'note'|'file'|'url'}]});else patch({ids:checked(row)?b.ids!.filter(x=>x!==row.id):[...(b.ids||[]),row.id]});}
 return <div className="lcc-editor">
  <div aria-label={tr('Ausgewählte Inhalte')}>{value.map((block,i)=>{const Icon=icons[block.kind],group=preview?.groups[i];return <div className="lcc-block" key={i}><Icon size={19} aria-hidden="true"/><div><button type="button" className="lcc-title" disabled={disabled} onClick={()=>open(i)}>{tr(contentTitle(block))}<ChevronRight size={16}/></button><p className="muted">{block.kind==='text'?tr('Fester Inhalt'):block.project_id?tr('Projekt')+' · '+(preview?.projects[block.project_id]?.title||projects.find(p=>p.id===block.project_id)?.title||tr('Lumen-Projekt')):tr('Eigene Inhalte')}</p><p className="muted">{block.kind==='text'?block.text:group?group.items.length+' '+tr(['tasks','inbox_tasks'].includes(block.kind)?(group.items.length===1?'Aufgabe':'Aufgaben'):block.kind==='conversations'?(group.items.length===1?'Beitrag':'Beiträge'):block.kind==='sources'?(group.items.length===1?'Quelle':'Quellen'):(group.items.length===1?'Änderung':'Änderungen'))+(group.items.length?' · '+[...new Set(group.items.map(r=>r.title))].slice(0,3).join(' · ')+(group.items.length>3?' …':''):''):(previewing?tr('Auswahl wird geprüft …'):tr('Auswahl noch nicht geprüft'))}</p></div><button type="button" className="lcc-icon" disabled={disabled} aria-label={tr(contentTitle(block))+' '+tr('entfernen')} onClick={()=>change(value.filter((_,j)=>j!==i))}><X size={16}/></button></div>;})}</div>
  <button type="button" ref={focus} className="lcc-add" disabled={disabled||value.length>=6} aria-expanded={!!selection} aria-controls={id} onClick={()=>open()}><Plus size={16}/>{tr('Inhalt hinzufügen')}</button>
  {selection&&<section className="lcc-picker" id={id} aria-labelledby={id+'-heading'}><header><h3 id={id+'-heading'}>{tr('Was möchtest du verwenden?')}</h3><button type="button" className="lcc-icon" onClick={close} aria-label={tr('Inhaltsauswahl schließen')}><X size={18}/></button></header>
   <fieldset disabled={checking||disabled}>
    {b?.kind!=='text'&&b?.kind!=='inbox_tasks'&&<><div className="lcc-context"><span>{tr('Inhalte aus')}</span><button type="button" aria-expanded={contexts} onClick={()=>{setContexts(v=>!v);if(!projects.length)void loadProjects();}}><FolderKanban size={16}/>{selection.project_id?(preview?.projects[selection.project_id]?.title||projects.find(p=>p.id===selection.project_id)?.title||tr('Lumen-Projekt')):tr('Alle eigenen Inhalte')}<ChevronDown size={16}/></button></div>{contexts&&<div className="lcc-contexts"><button type="button" aria-pressed={!selection.project_id} onClick={()=>{setContexts(false);if(b)choose(b.kind,null);else setSelection({...selection,project_id:null});}}>{tr('Alle eigenen Inhalte')}</button>{projects.map(p=><button type="button" key={p.id} aria-pressed={p.id===selection.project_id} onClick={()=>{setContexts(false);if(b)choose(b.kind,p.id);else setSelection({...selection,project_id:p.id});}}>{p.title}</button>)}{projectBusy&&<p role="status">{tr('Projekte werden geladen …')}</p>}{projectOffset!==null&&<button type="button" disabled={projectBusy} onClick={()=>void loadProjects(projectOffset)}>{tr('Weitere Projekte laden')}</button>}</div>}</>}
    <div className="lcc-kinds" role="group" aria-label={tr('Inhaltsbausteine')}>{(Object.keys(contentNames) as ContentKind[]).map(k=>{const Icon=icons[k];return <button type="button" key={k} aria-pressed={b?.kind===k} onClick={()=>choose(k)}><Icon size={18}/><span>{tr(contentNames[k])}<small>{tr(helps[k])}</small></span></button>;})}</div>
    {b&&<div className="lcc-choice">{b.kind==='text'?<label>{tr('Text für Lumen')}<textarea rows={4} value={b.text||''} onChange={e=>patch({text:e.target.value})}/></label>:b.kind==='changes'?<><h3>{tr('Nur Neues seit dem letzten erfolgreichen Durchlauf')}</h3><p className="muted">{tr('Neue oder geänderte Aufgaben, Gesprächsbeiträge und Quellen. Der erste Durchlauf verwendet den aktuellen Stand. Testläufe verbrauchen keine Änderungen.')}</p></>:<><h3>{tr(['tasks','inbox_tasks'].includes(b.kind)?'Welche Aufgaben?':b.kind==='conversations'?'Welche Gespräche?':'Welche Quellen?')}</h3>{scopes.length>0&&<div className="lcc-scopes" role="group" aria-label={tr('Inhaltsumfang')}>{scopes.map(([scope,label])=><button type="button" key={scope} aria-pressed={b.scope===scope} onClick={()=>patch({scope:scope as ContentBlock['scope']})}>{tr(label)}</button>)}</div>}{['tasks','inbox_tasks'].includes(b.kind)&&b.scope!=='selected'&&<p className="muted">{tr('Passende Aufgaben werden bei jedem Start neu ermittelt.')}</p>}{b.kind==='conversations'&&<p className="muted">{tr('Nur abgeschlossene Beiträge. Beim ersten Lauf werden alle bisherigen Beiträge verwendet.')}</p>}{inScope.length>0&&<label>{tr('Geladene Inhalte durchsuchen')}<input type="search" value={search} onChange={e=>setSearch(e.target.value)}/></label>}{filtered.map(row=>{const auto=['tasks','inbox_tasks'].includes(b.kind)&&b.scope!=='selected';return <label key={(row.kind||'')+row.id} className="lcc-item">{auto?<ListTodo size={16} aria-hidden="true"/>:<input type="checkbox" checked={checked(row)} disabled={row.eligible===false||!checked(row)&&(b.kind==='sources'?(b.refs?.length||0):(b.ids?.length||0))>=20} onChange={()=>toggle(row)}/>}<span>{row.title}<small>{['tasks','inbox_tasks'].includes(b.kind)?tr(row.state==='completed'?'Erledigt':'Offen')+(row.due?' · '+tr('Fällig am')+' '+calendarDateTime(row.due):''):b.kind==='sources'?tr(row.kind==='note'?'Lumen Notes':row.kind==='url'?'Webadresse · nur gespeicherte URL':'Datei')+(row.eligible===false?' · '+tr('Nicht für Lumen lesbar'):''):tr('Gespräch')}</small></span></label>;})}{loading&&<p role="status">{tr('Inhalte werden geladen …')}</p>}{!loading&&!filtered.length&&!error&&<p className="muted">{tr('Keine passenden Inhalte.')}</p>}{offset!==null&&<button type="button" disabled={loading} onClick={()=>void load(offset)}>{tr('Weitere Inhalte laden')}</button>}</>}</div>}
   </fieldset>{error&&<p className="error" role="alert">{error}<button type="button" disabled={loading||checking} onClick={()=>kind&&['tasks','inbox_tasks','conversations','sources'].includes(kind)?void load(0):void loadProjects()}>{tr('Erneut laden')}</button></p>}
   <footer><span className="muted" role="status">{checking?tr('Auswahl wird geprüft …'):b?.kind==='text'?tr('Fester Text'):b&&['tasks','inbox_tasks'].includes(b.kind)&&b.scope!=='selected'?tr('Dynamische Auswahl'):b?.kind==='changes'?tr('Seit letztem erfolgreichen Lauf'):((b?.kind==='sources'?b.refs?.length:b?.ids?.length)||0)+' '+tr('ausgewählt')}</span><div><button type="button" onClick={close}>{tr('Abbrechen')}</button><button type="button" className="primary" disabled={!b||!contentValid(b)||loading||checking||!!error} onClick={()=>void apply()}>{tr(selection.index<0?'Inhalt hinzufügen':'Änderungen übernehmen')}</button></div></footer>
  </section>}
  {previewError&&<p className="error" role="alert">{previewError} <button type="button" onClick={()=>setRetry(v=>v+1)}>{tr('Neu laden')}</button></p>}
  {value.length>0&&<details className="lcc-preview"><summary>{tr('Vorschau: Was Lumen erhält')}</summary>{previewing&&<p role="status">{tr('Auswahl wird geprüft …')}</p>}{preview&&<><p className="muted">{tr(preview.since?'Seit dem letzten erfolgreichen echten Lauf dieser Fassung.':'Erster echter Lauf dieser Fassung: aktueller Stand.')} {tr('Vorschau führt nichts aus.')}</p>{preview.groups.map((group,i)=><section key={i}><h3>{tr(contentTitle(value[i]))}</h3><ul>{group.items.map((item,j)=><li key={j}>{item.title||tr('Eigener Text')}{item.due?' · '+tr('Fällig am')+' '+calendarDateTime(item.due):''}</li>)}</ul>{!group.items.length&&<p className="muted">{tr('Keine passenden Inhalte.')}</p>}</section>)}</>}</details>}
 </div>;
}
