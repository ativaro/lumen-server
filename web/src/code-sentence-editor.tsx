import { accountZone } from "./account-zone.ts";
import {useEffect,useRef,useState} from 'react';
import {ArrowDown,ArrowUp,ArrowRight,ChevronDown,Clock3,Layers,ListFilter,ChevronRight,GitBranch,MousePointer2,Plus,Repeat2,Trash2,X} from 'lucide-react';
import {api} from './api';
import {gapped,tr,useLanguage,wallTime} from './i18n';
import {ClockEditor,clockLabel,defaultClock} from './code-clock-editor';
import {newFlow,type Flow} from './code-flow-editor';
import {sourceCapability,type SourceCapability} from './context-source';
import {routineZone} from './routine-words';
import {available,conditionZone,readsClock,config,defaultCondition,fields,flatten,legacyPdfError,makeNode,names,newSentence as newPlan,operators,patchTree,routineError,sourceWithKind,sourceWithTrigger,sentenceError as planError,tree,type Condition,type Node,type Project,type SentencePlan,type TreeNode} from './code-sentence-plan';
import {ActionPicker,useBlockCatalog,type BlockCatalog} from './code-action-picker';
import {FolderSource} from './code-folder-source';
import './code-sentence-editor.css';
import {AIActionEditor} from './code-ai-action';
import {isDesktopPresentation} from './app-routes';
import {EventChoice} from './code-event-choice';
import {MailSource} from './code-mail-source';
import {CalendarSource} from './code-calendar-source';
import {MailActionEditor} from './code-mail-action';
import {ContentEditor} from './code-content-editor';
import {contentTitle,type ContentBlock} from './code-content';
const sourceLimit='Projekt- und Ordnerquellen sind hier noch nicht verfügbar. Bestehende Zuordnungen bleiben erhalten.';
export const newSentence=():SentencePlan=>{const plan=newPlan();return {...plan,nodes:plan.nodes.map(n=>({...n,title:tr(n.title)}))};};
export const sentenceError=(plan:SentencePlan)=>tr(planError(plan));
function translatedNode(kind:string){const n=makeNode(kind);return {...n,title:tr(n.title),...(n.end?{end:{...n.end,title:tr(n.end.title)}}:{})};}
export type {Node,Project,SentencePlan};

type Destination={parent?:string;branch?:number|'otherwise'};
type Draft={node:TreeNode|null;destination?:Destination;original?:string;triggerOnly?:boolean};
const sourceNames:Record<string,string>={text:'Text',file:'Ausgewählte Quelle',message:'Eingefügte Nachricht',calendar:'Eingefügter Termin',project:'Lumen-Projekt'};
const comparisons:Record<string,string>={contains:'enthält',equals:'ist gleich',starts_with:'beginnt mit',ends_with:'endet mit',exists:'ist vorhanden',greater:'ist größer als',less:'ist kleiner als',at_least:'ist mindestens',at_most:'ist höchstens'};
function object(n:Node){try{return config(n);}catch{return {};}}
const calendarWhen=(trigger:Record<string,any>)=>trigger.event==='created'?tr('Wenn ein Termin erstellt wird'):trigger.event==='changed'?tr('Wenn sich ein Termin ändert'):(trigger.minutes??30)+' '+tr('Minuten vor Terminbeginn');
const eventChoices:Record<string,Record<string,string>>={
 project:{any:'Bei Projektänderung',task_created:'Wenn eine Projektaufgabe angelegt wird',task_status:'Wenn sich ein Aufgabenstatus ändert',material:'Wenn sich Projektmaterial ändert'},
 folder:{any:'Bei einer neuen oder geänderten Datei im Drive-Ordner',created:'Bei einer neuen Datei im Drive-Ordner',changed:'Bei einer geänderten Datei im Drive-Ordner'},
 note:{changed:'Wenn eine Notiz geändert wird',created:'Wenn eine Notiz angelegt wird'}
};
function triggerLabel(trigger:Record<string,any>|undefined,automaticOnly:boolean){
 if(!trigger)return tr(automaticOnly?'Automatischen Auslöser wählen':'Auf Knopfdruck');
 if(trigger.kind==='clock')return clockLabel({...newFlow(),clock:trigger.clock,timezone:trigger.timezone||'Europe/Zurich'});
 if(trigger.kind==='calendar')return calendarWhen(trigger);
 const choices=eventChoices[trigger.kind];
 if(choices)return tr(choices[trigger.event]||Object.values(choices)[0]);
 const labels:Record<string,string>={message:'Wenn eine neue Mail eintrifft',file:'Bei Dateiänderung',service:'Wenn ein Dienst etwas meldet'};
 return tr(labels[trigger.kind]||'Gespeicherter Auslöser');
}
export function sentenceValue(n:Node,projects:Project[]):string{
 const c=object(n),project=projects.find(p=>p.id===c.project_id)?.title||tr('Lumen-Projekt');
 if(n.kind==='manual'&&c.trigger?.kind==='calendar')return tr('Der auslösende Termin')+' · '+calendarWhen(c.trigger);
 if(n.kind==='manual'&&c.trigger?.kind==='message')return tr('Die eingegangene Mail')+(c.trigger.sender?' · '+tr('Absender')+': '+c.trigger.sender:'');
 if(n.kind==='manual')return [...(c.blocks?(c.blocks as ContentBlock[]).map(b=>tr(contentTitle(b))):[tr(sourceNames[c.kind]||'Text'),c.text]),c.sender&&tr('Absender')+': '+c.sender,c.subject&&tr('Betreff')+': '+c.subject,c.has_attachment&&tr('Anhang vorhanden'),c.ref&&tr('Fassung')+' '+c.ref.revision,c.project_id&&project,c.trigger?.kind==='folder'&&tr('Drive-Ordner')+' · '+tr('Fassung')+' '+c.trigger.revision,c.trigger?.kind==='clock'&&clockLabel({...newFlow(),clock:c.trigger.clock,timezone:c.trigger.timezone||'Europe/Zurich'})].filter(Boolean).join(' · ');
 if(['ai','ai_check','agent','filter_text','save_file','save_note'].includes(n.kind))return n.config;
 if(n.kind==='tool')return tr('Werkzeugfassung')+' '+c.revision;
 if(n.kind==='mail_action')return tr(({move:'In Mailordner verschieben',label:'Label hinzufügen',snooze:'Später vorlegen',reply:'Antwortentwurf vorbereiten',attachments:'Anhänge in Drive ablegen',project:'Im Projekt verknüpfen',important:'Wichtig markieren',read:'Als gelesen markieren',unread:'Als ungelesen markieren'} as Record<string,string>)[c.action]||'Mailaktion')+(c.label?' · '+c.label:'');
 if(n.kind==='notify')return n.title===tr(names.notify)?'':n.title;
 if(n.kind==='delay')return n.config+' '+tr('Sekunden');
 if(n.kind==='read_file')return n.config?tr('Ausgewählte Quelle')+' · '+tr('Fassung')+' '+c.revision:'';
 if(n.kind==='project_note'||n.kind==='create_task')return c.project_id?project+(c.revision!==undefined?' · '+tr('Fassung')+' '+c.revision:''):'';
 if(n.kind==='condition')return conditionLabel(c as Condition);
 return '';
}
function conditionLabel(c:Condition,depth=0):string{
 if('all' in c||'any' in c){const rows='all' in c?c.all:c.any,label=rows.map(v=>conditionLabel(v,depth+1)).join(' '+tr('all' in c?'UND':'ODER')+' ');return depth?'('+label+')':label;}
 if('not' in c)return tr('NICHT')+' ('+conditionLabel(c.not)+')';
 if(c.op==='exists')return tr(fields[c.field]?.[0]||c.field)+' '+tr(c.value?'ist vorhanden':'ist nicht vorhanden');
 return tr(fields[c.field]?.[0]||c.field)+' '+tr(comparisons[c.op]||c.op)+' '+(typeof c.value==='boolean'?tr(c.value?'Ja':'Nein'):String(c.value));
}
function ConditionEditor({value,change,keys,depth=0}:{value:Condition;change:(v:Condition)=>void;keys:string[];depth?:number}){
 const mode='all' in value?'all':'any' in value?'any':'not' in value?'not':'compare';
 const list='all' in value?value.all:'any' in value?value.any:[];
 const leaf='field' in value?value:{field:keys.includes('text')?'text':keys[0],op:'equals',value:''};
 const kind=fields[leaf.field]?.[1]||'text';
 const fresh=():Condition=>({field:keys.includes('text')?'text':keys[0],op:'exists',value:true});
 return <fieldset className="ls-condition"><legend>{tr('Bedingung')}</legend><label>{tr('Verknüpfung')}<select value={mode} onChange={e=>change(e.target.value==='all'?{all:[fresh()]}:e.target.value==='any'?{any:[fresh()]}:e.target.value==='not'?{not:fresh()}:fresh())}><option value="compare">{tr('Vergleich')}</option>{depth<4&&<><option value="all">{tr('Alle treffen zu (UND)')}</option><option value="any">{tr('Mindestens eine trifft zu (ODER)')}</option><option value="not">{tr('Trifft nicht zu (NICHT)')}</option></>}</select></label>
 {mode==='not'&&'not' in value?<ConditionEditor value={value.not} change={not=>change({not})} keys={keys} depth={depth+1}/>:mode==='all'||mode==='any'?<>{list.map((c,i)=><div className="ls-condition-row" key={i}><ConditionEditor value={c} change={v=>{const next=list.map((r,j)=>i===j?v:r);change(mode==='all'?{all:next}:{any:next});}} keys={keys} depth={depth+1}/><button type="button" aria-label={tr('Bedingung entfernen')} disabled={list.length===1} onClick={()=>{const next=list.filter((_,j)=>i!==j);change(mode==='all'?{all:next}:{any:next});}}><Trash2 size={16}/></button></div>)}<button type="button" disabled={list.length>=8} onClick={()=>change(mode==='all'?{all:[...list,fresh()]}:{any:[...list,fresh()]})}><Plus size={16}/>{tr('Bedingung ergänzen')}</button></>:<div className="ls-comparison"><label>{tr('Feld')}<select value={leaf.field} onChange={e=>{const field=e.target.value,k=fields[field][1];change({field,op:k==='text'?'contains':'equals',value:k==='boolean'?true:k==='number'?0:''});}}>{keys.map(k=><option value={k} key={k}>{tr(fields[k][0])}</option>)}</select></label><label>{tr('Vergleich')}<select value={leaf.op} onChange={e=>change({...leaf,op:e.target.value,value:e.target.value==='exists'?true:kind==='boolean'?true:kind==='number'?0:''})}>{operators[kind].map(op=><option key={op} value={op}>{tr(comparisons[op])}</option>)}</select></label><label>{tr('Wert')}{leaf.op==='exists'||kind==='boolean'?<select value={String(leaf.value)} onChange={e=>change({...leaf,value:e.target.value==='true'})}><option value="true">{tr('Ja')}</option><option value="false">{tr('Nein')}</option></select>:<input type={kind==='number'?'number':'text'} maxLength={2000} value={String(leaf.value)} onChange={e=>change({...leaf,value:kind==='number'?Number(e.target.value):e.target.value})}/>}</label></div>}
 </fieldset>;
}

function SourcePicker({value,change,onPending}:{value:Record<string,any>|undefined;change:(v:Record<string,any>|undefined)=>void;onPending:(v:boolean)=>void}){
 const [rows,setRows]=useState<SourceCapability[]>([]),[offset,setOffset]=useState<number|null>(0),[loading,setLoading]=useState(false),[error,setError]=useState(''),[selection,setSelection]=useState<SourceCapability|null>(null);
 const refKey=(ref:Record<string,any>)=>[ref.kind,ref.id,ref.revision,ref.mode===undefined?'reference':ref.mode].join(':');
 const catalog=useRef<AbortController|null>(null),checking=useRef<AbortController|null>(null),live=useRef(true),generation=useRef(0);
 useEffect(()=>{live.current=true;void load(0);return()=>{live.current=false;generation.current++;catalog.current?.abort();checking.current?.abort();};},[]);
 async function load(next:number){
  catalog.current?.abort();const c=new AbortController();catalog.current=c;setLoading(true);setError('');
  try{const page=await api<{items:SourceCapability[];next_offset:number|null}>('/context/sources?offset='+next,undefined,undefined,c.signal);if(!c.signal.aborted&&live.current){setRows(old=>next?[...old,...page.items]:page.items);setOffset(page.next_offset);}}
  catch(e){if(!c.signal.aborted&&live.current)setError((e as Error).message);}finally{if(!c.signal.aborted&&live.current)setLoading(false);}
 }
 async function select(key:string){
  checking.current?.abort();const token=++generation.current;setSelection(null);setError('');change(undefined);const row=rows.find(r=>refKey(r)===key);if(!row){onPending(false);return;}
  const c=new AbortController();checking.current=c;onPending(true);
  try{const checked=await sourceCapability(row,c.signal);if(c.signal.aborted||!live.current||token!==generation.current)return;
   if(!checked.supported){setError(tr(checked.reason||'Diese Quelle kann nicht gelesen werden.'));return;}
   if(checked.id!==row.id||checked.kind!==row.kind||checked.revision!==row.revision||checked.mode!==row.mode)throw Error(tr('Die Quelle wurde geändert. Bitte erneut auswählen.'));
   setSelection(checked);change({id:row.id,kind:row.kind,revision:row.revision,mode:row.mode});onPending(false);
  }catch(e){if(!c.signal.aborted&&live.current&&token===generation.current)setError((e as Error).message);}
 }
 const selected=value?refKey(value):'';
 return <section className="ls-source"><label>{tr('Ausgewählte Quelle')}<select value={selected} onChange={e=>void select(e.target.value)}><option value="">{tr('Quelle auswählen')}</option>{value&&!rows.some(r=>refKey(r)===selected)&&<option value={selected}>{value.kind} · {tr('Fassung')} {value.revision}</option>}{rows.map(r=><option key={refKey(r)} value={refKey(r)} disabled={!r.supported}>{r.title} · {r.kind} · v{r.revision}{r.supported?'':' · '+tr(r.reason)}</option>)}</select></label>
 {selection&&<p role="status">{selection.title} · {tr('Fassung')} {selection.revision} · {selection.format}</p>}
 {loading&&<p role="status">{tr('Quellen werden geladen …')}</p>}{offset!==null&&<button type="button" disabled={loading} onClick={()=>void load(offset)}>{tr('Weitere Quellen laden')}</button>}{error&&<p role="alert" className="error">{error}<button type="button" disabled={loading} onClick={()=>void load(0)}>{tr('Neu laden')}</button></p>}
 <p className="muted">{tr('Nur diese ausdrücklich gewählte Fassung wird verwendet. Änderungen oder entzogene Rechte erfordern eine neue Auswahl.')}</p></section>;
}

function ProjectPicker({value,change,projects,task,onPending}:{value:Record<string,any>;change:(v:Record<string,any>)=>void;projects:Project[];task?:boolean;onPending:(v:boolean)=>void}){
 const [items,setItems]=useState<Project[]>([]),[error,setError]=useState(''),[loading,setLoading]=useState(false),[loaded,setLoaded]=useState(''),[reload,setReload]=useState(0);
 const selected=value.project_id||'',revision=value.revision;
 useEffect(()=>{const c=new AbortController();setItems([]);setError('');setLoaded('');if(isDesktopPresentation()){setLoading(false);onPending(false);return()=>c.abort();}if(!selected){setLoading(false);onPending(false);return()=>c.abort();}setLoading(true);onPending(true);
  void api<{project:{revision:number};items?:(Project&{kind:string;archived:boolean})[]}>( (task?'/projects/':'/project-collections/')+selected,undefined,undefined,c.signal).then(r=>{if(c.signal.aborted)return;if(!task&&(!Number.isInteger(r.project.revision)||r.project.revision<1))throw Error(tr('Die Projektfassung fehlt. Bitte neu laden.'));setItems((r.items||[]).filter(v=>v.kind==='initiative'&&!v.archived));setLoaded(selected);onPending(false);if(!task&&revision===undefined)change({project_id:selected,revision:r.project.revision});}).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted){setLoading(false);}});return()=>c.abort();
 },[selected,task,reload]);
 if(isDesktopPresentation())return <p className="muted" role="status">{tr(sourceLimit)}</p>;
 return <section><label>{tr('Zielprojekt')}<select value={selected} onChange={e=>{setLoaded('');change(task?{project_id:e.target.value,parent_id:''}:{project_id:e.target.value});}}><option value="">{tr('Projekt auswählen')}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>{task&&<label>{tr('Vorhaben')}<select value={value.parent_id||''} disabled={loading||loaded!==selected} onChange={e=>change({project_id:selected,parent_id:e.target.value})}><option value="">{tr('Vorhaben auswählen')}</option>{items.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>}{loading&&<p role="status">{tr('Projekt wird geladen …')}</p>}{!task&&Number.isInteger(revision)&&<p>{tr('Ausgewählte Projektfassung')}: {revision}</p>}{error&&<p className="error" role="alert">{error} <button type="button" disabled={loading} onClick={()=>setReload(v=>v+1)}>{tr('Neu laden')}</button></p>}</section>;
}

function SourceEditor({value,change,projects,onPending,catalog,triggerOnly=false,automaticOnly=false}:{value:Record<string,any>;change:(v:Record<string,any>)=>void;projects:Project[];onPending:(v:boolean)=>void;catalog:BlockCatalog|null;triggerOnly?:boolean;automaticOnly?:boolean}){
 const latest=useRef(value);latest.current=value;
 const embedded=isDesktopPresentation();
 const trigger=value.trigger,clock=trigger?.kind==='clock'?trigger.clock:defaultClock();
 const flow:Flow={...newFlow(),clock,timezone:trigger?.timezone||'Europe/Zurich'};

 const patch=(p:Record<string,any>)=>change({...latest.current,...p});
 return <><label>{tr('Auslöser')}<select autoFocus disabled={!catalog} value={trigger?.kind||(automaticOnly?'':'manual')} onChange={e=>{onPending(false);change(sourceWithTrigger(value,e.target.value==='manual'?null:e.target.value==='clock'?{kind:'clock',clock:defaultClock(),timezone:accountZone()}:e.target.value==='folder'?{kind:'folder',folder_id:'',revision:0}:{kind:e.target.value}));}}>{automaticOnly&&<option value="" disabled>{tr('Automatischen Auslöser wählen')}</option>}{Object.entries({manual:'Auf Knopfdruck',clock:'Zu einem Zeitpunkt',file:'Bei Dateiänderung',project:'Bei Projektänderung',folder:'Drive-Ordner beobachten',message:'Wenn eine neue Mail eintrifft',calendar:'Wenn ein Termin ansteht',note:'Bei einem Notizereignis',service:'Wenn ein Dienst etwas meldet'}).filter(([k])=>(!automaticOnly||k!=='manual')&&(!catalog||k in catalog.triggers)).map(([k,t])=><option key={k} value={k} disabled={embedded&&['project','folder'].includes(k)}>{tr(t)}</option>)}</select></label>{embedded&&<p className="muted">{tr(sourceLimit)}</p>}
 {eventChoices[trigger?.kind]&&<label>{tr('Ereignis')}<select value={trigger.event||(trigger.kind==='note'?'changed':'any')} onChange={e=>patch({trigger:{...trigger,event:e.target.value}})}>{Object.entries(eventChoices[trigger.kind]).map(([k,t])=><option key={k} value={k}>{tr(t)}</option>)}</select></label>}
 {trigger?.kind==='folder'&&<label className="ls-check"><input type="checkbox" checked={!!trigger.recursive} onChange={e=>patch({trigger:{...trigger,recursive:e.target.checked}})}/>{tr('Unterordner einbeziehen')}</label>}
 {['note','service'].includes(trigger?.kind)&&<EventChoice value={value} change={change} onPending={onPending}/>}
 {trigger?.kind==='calendar'&&<CalendarSource value={value} change={change} onPending={onPending}/>}
 {trigger?.kind==='message'&&<MailSource value={value} change={change} onPending={onPending}/>}
 {trigger?.kind==='file'&&<p className="muted">{tr('Beobachtet die ausdrücklich gewählte Drive-Datei. Neue Dateien in einem Ordner sind damit nicht abgedeckt.')}</p>}
 {trigger?.kind==='clock'&&<ClockEditor automaticOnly={automaticOnly} flow={flow} change={next=>change(sourceWithTrigger(value,next.clock?.kind==='manual'?null:{kind:'clock',clock:next.clock||clock,timezone:next.timezone}))}/>}
 {!['message','calendar','note','service'].includes(trigger?.kind)&&!triggerOnly&&<label>{tr('Eingabequelle')}<select value={value.kind||'text'} onChange={e=>{onPending(false);change(sourceWithKind(value,e.target.value));}}>{Object.entries(sourceNames).map(([k,t])=><option value={k} key={k} disabled={embedded&&k==='project'||(trigger?.kind==='folder'&&k!=='file')||['file','project'].includes(trigger?.kind)&&trigger.kind!==k}>{tr(t)}</option>)}</select></label>}
 {!['message','calendar','note','service'].includes(trigger?.kind)&&(!triggerOnly||['folder','file','project'].includes(trigger?.kind))&&(trigger?.kind==='folder'?embedded?<p className="muted" role="status">{tr(sourceLimit)}</p>:<FolderSource value={value} change={change} onPending={onPending}/>:value.kind==='file'?<SourcePicker value={value.ref} change={ref=>patch({ref})} onPending={onPending}/>:value.kind==='project'?<ProjectPicker value={value} change={p=>{const {revision:_,...rest}=latest.current;change({...rest,kind:'project',...p});}} projects={projects} onPending={onPending}/>:<>
 {value.kind==='message'&&<><label>{tr('Absender')}<input value={value.sender||''} maxLength={8000} onChange={e=>patch({sender:e.target.value})}/></label><label>{tr('Betreff')}<input value={value.subject||''} maxLength={8000} onChange={e=>patch({subject:e.target.value})}/></label><label className="ls-check"><input type="checkbox" checked={!!value.has_attachment} onChange={e=>patch({has_attachment:e.target.checked})}/>{tr('Anhang vorhanden')}</label></>}
 {value.kind==='calendar'&&<label>{tr('Betreff')}<input value={value.subject||''} maxLength={8000} onChange={e=>patch({subject:e.target.value})}/></label>}
 <label>{tr(value.kind==='text'?'Text':value.kind==='calendar'?'Termintext':'Nachrichtentext')}<textarea rows={5} value={value.text||''} onChange={e=>patch({text:e.target.value})}/></label>{['message','calendar'].includes(value.kind)&&<p className="muted">{tr('Eingefügter Inhalt. Keine Verbindung zu einem Nachrichten- oder Kalenderdienst.')}</p>}</>)}
</>;
}

export function SentenceBuilder({value,change,projects,disabled=false,routine=false,requestEdit,entryId,revision,dirty=false,automaticOnly=false,compactInstructions=false,purpose,onPurposeChange,living=false,zone=accountZone()}:{/** The zone the saved entry remembers, null from before it did. Without it: the one a save will keep. */zone?:string|null;living?:boolean;purpose?:string;onPurposeChange?:(value:string)=>void;value:SentencePlan;change:(v:SentencePlan)=>void;projects:Project[];disabled?:boolean;routine?:boolean;requestEdit?:()=>Promise<boolean>;entryId?:string;revision?:number;dirty?:boolean;automaticOnly?:boolean;compactInstructions?:boolean}){
 useLanguage();
 const {catalog,error:catalogError,reload:reloadCatalog}=useBlockCatalog();
 const [draft,setDraft]=useState<Draft|null>(null),[error,setError]=useState(''),[pending,setPending]=useState(false);
 const [field,setField]=useState<''|'source'|'purpose'|'more'>('');
 const [example,setExample]=useState('match');
 const [contentLabels,setContentLabels]=useState<string[]>([]);
 const dialog=useRef<HTMLDialogElement>(null),returnFocus=useRef<HTMLElement|null>(null),opening=useRef(false),live=useRef(true),latest=useRef('');
 let items:TreeNode[]=[];let malformed='';try{items=tree(value);}catch(e){malformed=(e as Error).message;}
 const signature=JSON.stringify(value);
 latest.current=signature;
 useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
 useEffect(()=>{setDraft(null);setError('');setPending(false);},[signature]);
 useEffect(()=>{if(disabled){setDraft(null);setError('');setPending(false);}},[disabled]);
 useEffect(()=>{if(draft){dialog.current?.showModal();(dialog.current?.querySelector<HTMLElement>('input,select,textarea')||dialog.current?.querySelector<HTMLElement>('button'))?.focus();}else{dialog.current?.close();returnFocus.current?.focus();}},[!!draft]);
 function close(){setDraft(null);setPending(false);setError('');}
 async function open(node:TreeNode|null,destination?:Destination,triggerOnly=false,pickReplacement=false){
  if(opening.current||disabled&&!requestEdit)return;
  returnFocus.current=document.activeElement as HTMLElement;opening.current=true;
  try{
   if(disabled&&!(await requestEdit?.()))return;
   if(!live.current||latest.current!==signature)return;
   setError('');setPending(false);setDraft({node:node&&!pickReplacement?structuredClone(node):null,triggerOnly,...(destination?{destination}:node?{original:node.id}:{})});
  }catch(e){if(live.current)setError((e as Error).message);}finally{opening.current=false;}
 }
 function update(node:TreeNode){setDraft(d=>d?{...d,node}:d);setError('');}
 function updateConfig(v:Record<string,any>|undefined){setDraft(d=>d?.node?{...d,node:{...d.node,config:v?JSON.stringify(v):''}}:d);setError('');}
 function publish(next:TreeNode[]){change(flatten(next,value.version));}
 function listChange(next:TreeNode[],destination:Destination):TreeNode[]{
  if(!destination.parent){if(next.some(n=>n.kind==='manual'))return next;const selected=new Set(next.map(n=>n.id));let cursor=0;return items.map(n=>selected.has(n.id)?next[cursor++]:n);}
  return patchTree(items,destination.parent,n=>destination.branch==='otherwise'?{...n,otherwise:next}:typeof destination.branch==='number'?{...n,cases:n.cases!.map((c,i)=>i===destination.branch?{...c,steps:next}:c)}:{...n,steps:next});
 }
 function add(destination:Destination={}){open(null,destination);}
 function append(next:TreeNode[],destination:Destination,n:TreeNode):TreeNode[]{
  if(!destination.parent){if(n.kind==='condition'){let at=1;while(next[at]?.kind==='condition')at++;return [...next.slice(0,at),n,...next.slice(at)];}return [...next,n];}
  return patchTree(next,destination.parent,p=>destination.branch==='otherwise'?{...p,otherwise:[...p.otherwise!,n]}:typeof destination.branch==='number'?{...p,cases:p.cases!.map((c,i)=>i===destination.branch?{...c,steps:[...c.steps,n]}:c)}:{...p,steps:[...p.steps!,n]});
 }
 function apply(){
  if(!draft?.node||pending||disabled)return;if(automaticOnly&&draft.node.kind==='manual'&&!object(draft.node).trigger){setError(tr('Wähle einen automatischen Auslöser.'));return;}const next=draft.original?patchTree(items,draft.original,()=>draft.node):append(items,draft.destination!,draft.node),plan=flatten(next,value.version),issue=routine?routineError(plan):planError(plan);
  if(issue&&issue!=='Bitte eine Aktion ergänzen.'&&!(value.version===2&&issue===legacyPdfError)){setError(tr(issue));return;}
  publish(next);close();
 }
 function renderList(list:TreeNode[],destination:Destination={},depth=0){return <ol className="ls-steps">{list.map((n,i)=>{const detail=n.kind==='manual'||compactInstructions&&['ai','ai_check','agent'].includes(n.kind)?'':sentenceValue(n,projects);return <li className="ls-step" key={n.id}>
  <div className="ls-sentence-line">{n.kind!=='manual'&&(depth||i>1)?<span className="ls-join">{tr(i===0&&depth?'dann':'und danach')}</span>:null}<button type="button" className="ls-chip" disabled={disabled&&!requestEdit} onClick={()=>void open(n)}><span aria-hidden="true">{n.kind==='manual'?<MousePointer2 size={19}/>:n.kind==='choose'||n.kind==='condition'?<GitBranch size={19}/>:n.kind==='for_each'?<Repeat2 size={19}/>:<ChevronRight size={19}/>}</span><span>{n.kind==='manual'?tr(value.version===2?'Auf Knopfdruck':object(n).trigger?.kind==='clock'?'Zu einem Zeitpunkt':object(n).trigger?.kind==='message'?'Wenn eine neue Mail eintrifft':object(n).trigger?.kind==='file'?'Bei Dateiänderung':object(n).trigger?.kind==='project'?'Bei Projektänderung':object(n).trigger?.kind==='folder'?'Drive-Ordner beobachten':'Auf Knopfdruck'):n.kind==='notify'?tr(names.notify):n.title}</span></button>{n.kind==='manual'&&value.version===3&&(object(n).kind!=='text'||object(n).text||object(n).trigger)&&<span className="ls-source-caption">{tr('mit')} <button type="button" className="ls-chip ls-source-chip" disabled={disabled&&!requestEdit} onClick={()=>void open(n)}>{tr(sourceNames[object(n).kind]||'Text')}{object(n).ref&&<> · {tr('Fassung')} {object(n).ref.revision}</>}</button></span>}
  {n.kind==='manual'&&items.length>1&&<span className="ls-join">{tr('soll Lumen')}</span>}
  {detail&&<><span className="ls-join">{tr(({notify:'mit Titel',save_note:'mit Titel',create_task:'im Projekt',project_note:'im Projekt',read_file:'aus',save_file:'in',delay:'für',condition:'wenn'} as Record<string,string>)[n.kind]||'mit')}</span><button type="button" className="ls-chip ls-value" disabled={disabled&&!requestEdit} title={detail} onClick={()=>void open(n)}>{detail.length>240?detail.slice(0,240)+'…':detail}</button></>}
  {n.kind!=='manual'&&<span className="ls-manage"><button type="button" disabled={disabled||i===0||list[i-1]?.kind==='manual'} aria-label={tr('Nach oben')+': '+n.title} onClick={()=>{const next=[...list];[next[i-1],next[i]]=[next[i],next[i-1]];publish(listChange(next,destination));}}><ArrowUp size={16}/></button><button type="button" disabled={disabled||i===list.length-1} aria-label={tr('Nach unten')+': '+n.title} onClick={()=>{const next=[...list];[next[i+1],next[i]]=[next[i],next[i+1]];publish(listChange(next,destination));}}><ArrowDown size={16}/></button><button type="button" disabled={disabled} aria-label={tr('Entfernen: ')+n.title} onClick={()=>publish(patchTree(items,n.id,()=>null))}><Trash2 size={16}/></button></span>}</div>
  {n.kind==='choose'&&<div className="ls-branches">{n.cases!.map((c,j)=><section key={j}><button className="ls-condition-chip" type="button" disabled={disabled&&!requestEdit} onClick={()=>void open(n)}>{tr('falls')} {conditionLabel(c.when)}</button>{renderList(c.steps,{parent:n.id,branch:j},depth+1)}<button className="ls-add" type="button" disabled={disabled&&!requestEdit||depth>=3} onClick={()=>add({parent:n.id,branch:j})}><Plus size={16}/>{tr('Aktion in diesem Weg ergänzen')}</button></section>)}<section><p>{tr('sonst')}</p>{renderList(n.otherwise!,{parent:n.id,branch:'otherwise'},depth+1)}<button className="ls-add" type="button" disabled={disabled&&!requestEdit||depth>=3} onClick={()=>add({parent:n.id,branch:'otherwise'})}><Plus size={16}/>{tr('Aktion im Sonst-Weg ergänzen')}</button></section></div>}
  {n.kind==='for_each'&&<div className="ls-branches"><p className="muted">{tr('Für höchstens 20 Textzeilen · höchstens 1.000 Schritte pro Durchlauf.')}</p>{renderList(n.steps!,{parent:n.id},depth+1)}<button type="button" className="ls-add" disabled={disabled&&!requestEdit||depth>=3} onClick={()=>add({parent:n.id})}><Plus size={16}/>{tr('Aktion in der Wiederholung ergänzen')}</button></div>}
 </li>;})}</ol>;}
 const current=draft?.node,c=current?object(current):{},fieldPlan=current&&draft?.destination?flatten(append(items,draft.destination,current),value.version):value,index=current?fieldPlan.nodes.findIndex(n=>n.id===current.id):-1,keys=available(fieldPlan,index<0?fieldPlan.nodes.length:index);
 const start=items[0],startValue=start?object(start):{},blocks:ContentBlock[]=startValue.blocks||(startValue.kind==='text'&&startValue.text?[{kind:'text',text:startValue.text}]:[]);
 const firstAction=items.findIndex((n,i)=>i>0&&n.kind!=='condition'),gates=items.slice(1,firstAction<0?items.length:firstAction);
 const daily=startValue.trigger?.kind==='clock'&&startValue.trigger.clock?.kind==='daily';
 const readIn=readsClock(value)?conditionZone(startValue.trigger,zone):'';
 // The chosen contents count their days as the run does (code_context.rs); they never come from outside.
 const contentZone=zone&&startValue.trigger?.kind!=='clock'?zone:startValue.trigger?.timezone||'Europe/Zurich';
 const when=living&&daily?tr('Jeden Tag um')+' '+wallTime(startValue.trigger.clock.time):triggerLabel(startValue.trigger,automaticOnly);
 function setContents(next:ContentBlock[]){if(!start)return;const source:Record<string,any>=next.length&&!['file','folder','project'].includes(startValue.trigger?.kind)?{kind:'text',text:'',...(startValue.trigger?{trigger:startValue.trigger}:{})}:{...startValue};if(next.length)source.blocks=next;else delete source.blocks;if(source.kind==='text')source.text='';publish(patchTree(items,start.id,n=>({...n,config:JSON.stringify(source)})));}
 const projectName=startValue.kind==='project'&&projects.find(p=>p.id===startValue.project_id)?.title;
 const inputLabel=startValue.trigger?.kind==='calendar'?tr('den auslösenden Termin')
   :startValue.trigger?.kind==='message'?tr('die eingegangene Mail')
   :contentLabels.join(' '+tr('sowie')+' ')||(projectName?tr('das Projekt')+' „'+projectName+'“':tr('die ausgewählten Inhalte'));
 const addCondition=<button type="button" className="ls-add" disabled={disabled&&!requestEdit||!catalog||value.nodes.length>=60} onClick={()=>void open(translatedNode('condition'),{})}><Plus size={16}/>{tr('Bedingung ergänzen')}</button>;
 const actions=items.slice(1).filter(n=>!gates.some(g=>g.id===n.id));
 const eventInput=['message','calendar','note','service'].includes(startValue.trigger?.kind);
 const externalInput=startValue.kind!=='text'&&!startValue.blocks;
 const input=startValue.trigger?.kind==='note'?tr('die auslösende Notiz'):startValue.trigger?.kind==='service'?tr('die Dienstmeldung'):eventInput?inputLabel:contentLabels.length?contentLabels.join(' '+tr('sowie')+' '):blocks.length?blocks.map(b=>tr(contentTitle(b))).join(', '):externalInput?sentenceValue(start,projects):tr('den eingegebenen Text');
 const toggle=(part:'source'|'purpose'|'more')=>setField(old=>old===part?'':part);
 const otherEvents:Record<string,string>={clock:'Der nächste geplante Zeitpunkt liegt noch in der Zukunft.',manual:'Es gibt neue Inhalte. Du hast den Ablauf noch nicht gestartet.',message:'Die Mail trifft in einem anderen Ordner ein.',calendar:'Der Termin gehört zu einem anderen Kalender.',folder:'Eine Datei außerhalb des gewählten Ordners wird geändert.',project:'Ein anderes Projekt wird geändert.',file:'Eine andere Datei wird geändert.'};
 const eventExamples:Record<string,string>={clock:'Der geplante Zeitpunkt ist erreicht.',file:'Eine neue Fassung der gewählten Datei liegt vor.',folder:'Eine Datei im gewählten Ordner wurde geändert.',project:'Im gewählten Projekt hat sich etwas geändert.',message:'Eine Mail trifft ein, die zum gewählten Auslöser passt.',calendar:startValue.trigger?.event==='created'?'Ein Termin wird im gewählten Kalender angelegt.':startValue.trigger?.event==='changed'?'Ein Termin im gewählten Kalender wird geändert.':'Der gewählte Abstand zum Terminbeginn ist erreicht.',note:'Das gewählte Notizereignis tritt ein.',service:'Der gewählte Dienst meldet das Ereignis.',manual:'Du startest den Ablauf.'};
 const actionPhrase=(node:TreeNode)=>{
   if(node.kind==='notify')return tr('mir Bescheid geben');
   // Lumen's own verbs go small inside the sentence, in either language; a title she wrote stays as it is.
  const own=['Zusammenfassen','Übersetzen','Beschreiben','Erklären'].find(word=>node.title===word||node.title===tr(word));
  return own?tr(own).toLocaleLowerCase():node.title;
 };
 const livingChip=(label:string,fn:()=>void,aria?:string)=><button type="button" className="ls-word" disabled={disabled} aria-label={aria} onClick={fn}>{label}</button>;
 return <section className={'ls-builder'+(value.version===3?' ls-flat':'')} aria-label={tr('Lebendiger Satz')}><h2 className="sr-only">{tr('Dein Ablauf in einem Satz')}</h2>
 {catalogError&&<p className="error" role="alert">{catalogError} <button type="button" onClick={reloadCatalog}>{tr('Neu laden')}</button></p>}
 {routineZone(readIn)&&<p className="muted">{tr('Uhrzeit und Wochentag in Bedingungen gelten in der Zeitzone {0}.').replace('{0}',readIn)}</p>}
 {malformed?<p role="alert" className="error">{tr(malformed)}</p>:living&&value.version===3?<div className="ls-living">
  <p className="ls-instruction">{tr('Wähle die unterstrichenen Wörter, um deinen Ablauf zu gestalten.')}</p>
  <div className="ls-prose">
    {gapped(tr(purpose?.trim()?'{wann} soll Lumen {inhalt} verwenden{bedingungen} und {aktionen}, damit {zweck}.':'{wann} soll Lumen {inhalt} verwenden{bedingungen} und {aktionen}.'),{
      wann:livingChip(when,()=>void open(start,undefined,true),tr('Auslöser')+' · '+when),
      inhalt:livingChip(input,()=>eventInput||externalInput?void open(start):toggle('source'),tr('Inhalte')+' · '+input),
      bedingungen:gates.map(n=><span key={n.id}>, {tr('nur wenn')} {livingChip(conditionLabel(object(n) as Condition),()=>void open(n))}</span>),
      aktionen:actions.length?actions.map((n,i)=><span key={n.id}>{i>0?' '+tr('und danach')+' ':''}{livingChip(actionPhrase(n),()=>void open(n,undefined,false,n.kind==='notify'))}</span>):livingChip(tr('eine Aktion wählen'),()=>add()),
      zweck:purpose?.trim()&&livingChip(purpose.trim().replace(/^(damit|so that)\s+/i,'').replace(/[.!?]$/,''),()=>toggle('purpose')),
    })}{!purpose?.trim()&&<> {livingChip(tr('Zweck ergänzen'),()=>toggle('purpose'))}</>}
  </div>
  <div hidden={field!=='source'}>{!eventInput&&<ContentEditor expanded={field==='source'} dirty={dirty} timezone={contentZone} planKey={signature} value={blocks} change={setContents} disabled={disabled} entryId={entryId} revision={revision} summary={setContentLabels}/>}</div>
  {field==='purpose'&&<div className="ls-purpose"><label>{tr('Warum soll Lumen das tun?')}<input autoFocus disabled={disabled} value={purpose||''} maxLength={2000} onChange={e=>onPurposeChange?.(e.target.value)}/></label><div className="lc-actions">{['ich rechtzeitig reagieren kann','ich den Überblick behalte','mein Team informiert ist'].map(reason=><button key={reason} type="button" disabled={disabled} onClick={()=>{onPurposeChange?.(tr(reason));setField('');}}>{tr(reason)}</button>)}</div></div>}
  <button className="ls-extend" type="button" aria-expanded={field==='more'} onClick={()=>toggle('more')}><Plus size={16}/>{tr('Satz erweitern')}</button>
  {field==='more'&&<div className="ls-more"><div className="lc-actions">{!eventInput&&<button type="button" disabled={disabled} onClick={()=>setField('source')}>{tr('Inhalt hinzufügen')}</button>}{addCondition}<button type="button" disabled={disabled||!catalog||value.nodes.length>=60} onClick={()=>add()}><Plus size={16}/>{tr('Aktion ergänzen')}</button></div>{renderList(items.slice(1))}</div>}
  <section className="ls-example" aria-label={tr('So reagiert Lumen')}><header><h3>{tr('So reagiert Lumen')}</h3><label>{tr('Beispiel')} <select value={example} onChange={e=>setExample(e.target.value)}><option value="match">{tr('Passender Auslöser')}</option><option value="miss">{tr('Anderes Ereignis')}</option></select></label></header><p>{tr(example==='match'?(eventExamples[startValue.trigger?.kind||'manual']||'Der gespeicherte Auslöser tritt ein.'):(otherEvents[startValue.trigger?.kind||'manual']||'Ein anderes Ereignis tritt ein.'))}</p><p aria-live="polite">{example!=='match'?tr('Dieser Ablauf würde nicht starten.'):!gates.length&&actions.length===1&&actions[0].kind==='notify'?tr('Lumen würde dir eine Mitteilung anzeigen.'):!actions.length?tr('Wähle eine Aktion für dieses Ereignis.'): <>{tr(gates.length?'Wenn alle Bedingungen zutreffen, wären die Schritte':'Vorgesehene Schritte')}{' · '}{actions.map(n=>n.title).join(' → ')}</>}</p></section>
 </div>:value.version===3?<>
  <div className="ls-flat-step"><h3><Layers size={16}/>{tr('Was?')}</h3><div className="ls-flat-content">{!startValue.blocks&&startValue.kind!=='text'&&<button type="button" disabled={disabled&&!requestEdit} onClick={()=>void open(start)}>{sentenceValue(start,projects)}</button>}{['message','calendar'].includes(startValue.trigger?.kind)?<p className="muted">{tr(startValue.trigger?.kind==='calendar'?'Der auslösende Termin mit Zeit, Ort und Teilnehmern.':'Die neu eingegangene Mail mit Absender, Betreff, Text und Anhängen.')}</p>:<ContentEditor dirty={dirty} timezone={contentZone} planKey={signature} value={blocks} change={setContents} disabled={disabled} entryId={entryId} revision={revision} summary={setContentLabels}/>}</div></div>
  <div className="ls-flat-step"><h3><Clock3 size={16}/>{tr('Wann?')}</h3><div className="ls-flat-content ls-trigger-actions"><button type="button" disabled={disabled&&!requestEdit||!catalog} onClick={()=>void open(start,undefined,true)}>{when}<ChevronDown size={16}/></button>{!routine&&!gates.length&&addCondition}</div></div>
  {!routine&&gates.length>0&&<div className="ls-flat-step"><h3><ListFilter size={16}/>{tr('Nur wenn …')}</h3><div className="ls-flat-content">{renderList(gates)}{addCondition}</div></div>}
  {(purpose||onPurposeChange)&&<div className="ls-flat-step"><h3>{tr('Warum?')}</h3><div className="ls-flat-content">{onPurposeChange
    ? <input aria-label={tr('Warum soll Lumen das tun?')} placeholder={tr('Zweck ergänzen (optional)')} disabled={disabled} maxLength={2000} value={purpose??''} onChange={e=>onPurposeChange(e.target.value)}/>
    : purpose}</div></div>}
  <div className="ls-flat-step"><h3><ArrowRight size={16}/>{tr('Führt zu')}</h3><div className="ls-flat-content">{renderList(items.filter(n=>n.kind!=='manual'&&!gates.some(g=>g.id===n.id)))}<button type="button" className="ls-add" disabled={disabled&&!requestEdit||!catalog||value.nodes.length>=60} onClick={()=>add()}><Plus size={16}/>{tr('Aktion ergänzen')}</button></div></div>
  {items.length>1&&<div className="ls-flat-summary"><span>{tr('Dein Ablauf, als Satz')}</span><p aria-live="polite">{gapped(tr(items.length===2&&items[1].kind==='notify'?'{wann} soll Lumen {inhalt} verwenden und dich informieren.':'{wann} soll Lumen {inhalt} verwenden und anschließend {schritte}.'),{
    wann:automaticOnly&&!startValue.trigger?tr('Sobald der gewählte Auslöser eintritt'):when,inhalt:inputLabel,
    schritte:items.slice(1).map(n=>n.kind==='condition'?tr('nur wenn')+' '+conditionLabel(object(n) as Condition):n.kind==='notify'?tr('dich informieren'):n.title).join(' '+tr('und danach')+' '),
  })}</p></div>}
 </>:<><div className="ls-sentence">{renderList(items)}{items.length===1&&<p className="ls-empty">{gapped(tr('soll Lumen {aktion}.'),{aktion:<button type="button" className="ls-chip" disabled={disabled&&!requestEdit} onClick={()=>add()}><Plus size={19}/>{tr('eine Aktion ausführen')}</button>})}</p>}</div><button type="button" className="ls-add" disabled={disabled&&!requestEdit||!catalog||value.nodes.length>=14} onClick={()=>add()}><Plus size={18}/>{tr('Aktion ergänzen')}</button></>}
 {value.version===2&&<p className="muted">{tr('Jeder hervorgehobene Satzteil ist bearbeitbar. Änderungen gelten erst nach dem Speichern.')}</p>}
 {value.version===2&&planError(value)===legacyPdfError&&<p className="error" role="status">{tr(legacyPdfError)}</p>}
 {value.version===2&&<p className="muted">{tr('Vorhandener Ablauf · Version 2. Kennungen und Einstellungen bleiben erhalten.')}</p>}
 <dialog className="ls-dialog" ref={dialog} aria-labelledby="ls-dialog-title" onCancel={e=>{e.preventDefault();close();}}>{draft&&<><header><h2 id="ls-dialog-title">{tr(!current?'Lumen · Aktion wählen':current.kind==='manual'?'Lumen · Start bearbeiten':draft.original?'Lumen · Aktion bearbeiten':'Lumen · Aktion ergänzen')}</h2><button type="button" onClick={close} aria-label={tr('Schließen')}><X size={20}/></button></header>{!current?(catalog?<ActionPicker catalog={catalog} version={value.version} routine={routine} select={update}/>:<p role="status">{tr('Katalog wird geladen …')}</p>):<form onSubmit={e=>{e.preventDefault();apply();}}>
 <fieldset disabled={disabled}>{current.kind!=='manual'&&<label>{tr('Bezeichnung')}<input value={current.title} maxLength={160} required onChange={e=>update({...current,title:e.target.value})}/></label>}
 {current.kind==='manual'?(value.version===3?<SourceEditor automaticOnly={automaticOnly} key={current.id+':'+c.kind} value={c} change={updateConfig} projects={projects} onPending={setPending} catalog={catalog} triggerOnly={draft.triggerOnly}/>:<p>{tr('Dieser vorhandene Ablauf startet manuell.')}</p>):current.kind==='read_file'?<SourcePicker value={current.config?c:undefined} change={updateConfig} onPending={setPending}/>:['project_note','create_task'].includes(current.kind)?<ProjectPicker key={current.id} value={c} change={updateConfig} projects={projects} task={current.kind==='create_task'} onPending={setPending}/>:current.kind==='condition'?<ConditionEditor value={c as Condition} change={updateConfig} keys={keys}/>:current.kind==='choose'?<div className="ls-case-editor">{current.cases!.map((item,i)=><section key={i}><h3>{tr('Weg')} {i+1}</h3><ConditionEditor value={item.when} change={when=>update({...current,cases:current.cases!.map((v,j)=>i===j?{...v,when}:v)})} keys={keys}/><p className="muted">{item.steps.length} {tr('Aktionen in diesem Weg')}</p><button type="button" disabled={current.cases!.length===1} onClick={()=>update({...current,cases:current.cases!.filter((_,j)=>i!==j)})}>{tr('Weg mit seinen Aktionen entfernen')}</button></section>)}<button type="button" disabled={current.cases!.length>=12} onClick={()=>update({...current,cases:[...current.cases!,{when:defaultCondition(),steps:[]}]})}><Plus size={16}/>{tr('Weg ergänzen')}</button><p>{tr('Aktionen ergänzt du anschließend im jeweiligen Weg des Satzes.')}</p></div>:current.kind==='for_each'?<p>{tr('Der vorherige Text wird in höchstens 20 Zeilen aufgeteilt. Ergänze die Aktionen anschließend innerhalb der Wiederholung im Satz. Verschachtelung höchstens drei Ebenen; insgesamt höchstens 1.000 Schritte.')}</p>:current.kind==='delay'?<label>{tr('Wartezeit in Sekunden')}<input type="number" min={0} max={3600} required value={current.config} onChange={e=>update({...current,config:e.target.value})}/></label>:current.kind==='mail_action'?<MailActionEditor value={c} change={updateConfig} account={startValue.trigger?.account_id} projects={projects}/>:current.kind==='tool'?<p>{current.title} · {tr('Diese gespeicherte Fassung wird ausgeführt. Zum Wechseln die Aktion neu auswählen.')}</p>:current.kind==='agent'?<label>{tr('Was soll Lumen erledigen?')}<textarea rows={5} value={current.config} onChange={e=>update({...current,config:e.target.value})}/><span className="muted">{tr('Lumen nutzt verfügbare Tools und Skills. Testläufe simulieren diesen Schritt ohne Werkzeugaufrufe.')}</span></label>:['ai','ai_check'].includes(current.kind)?<AIActionEditor value={current.config} check={current.kind==='ai_check'} change={(config,title)=>update({...current,config,...(title?{title}:{})})}/>:['filter_text','save_file','save_note'].includes(current.kind)?<label>{tr(current.kind==='save_file'?'Dateiname (.txt)':current.kind==='save_note'?'Titel der neuen Notiz':current.kind==='filter_text'?'Zeilen enthalten':'Auftrag')}<textarea rows={current.kind==='ai'||current.kind==='ai_check'?5:2} maxLength={['ai','ai_check'].includes(current.kind)?4096:200} value={current.config} onChange={e=>update({...current,config:e.target.value})}/></label>:<p>{tr(current.kind==='approval'?'Ergebnis prüfen, bevor die nächsten Aktionen laufen.':current.kind==='if_pdf'?'PDF weiterverarbeiten; andere Dateien zum nächsten Melden überspringen.':'Das vorherige Ergebnis wird in Lumen angezeigt.')}</p>}
 {living&&draft.original&&current.kind!=='manual'&&!current.cases&&!current.steps&&<button type="button" disabled={disabled} onClick={()=>{setPending(false);setError('');setDraft({...draft,node:null});}}>{tr('Baustein wechseln')}</button>}
 {current.kind==='manual'&&<details><summary>{tr('Bezeichnung anpassen · optional')}</summary><label>{tr('Bezeichnung')}<input value={current.title} maxLength={160} required onChange={e=>update({...current,title:e.target.value})}/></label></details>}
 {current.kind==='save_note'&&<p className="muted">{tr('Das Feld bestimmt den Titel. Der Inhalt kommt aus dem Start oder dem vorherigen Schritt. Ein Test legt keine Notiz an.')}</p>}
 </fieldset>{pending&&<p role="status">{tr('Auswahl wird geprüft …')}</p>}{error&&<p className="error" role="alert">{error}</p>}<footer><button type="button" onClick={close}>{tr('Abbrechen')}</button><button type="submit" className="primary" disabled={pending||disabled}>{tr('Übernehmen')}</button></footer></form>}</>}</dialog>
 </section>;
}
