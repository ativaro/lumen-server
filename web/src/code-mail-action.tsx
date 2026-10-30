import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {Project} from './code-sentence-plan';
export function MailActionEditor({value,change,account,projects}:{value:Record<string,any>;change:(v:Record<string,any>)=>void;account?:string;projects:Project[]}){
 const chosen=useRef('');
 const [folders,setFolders]=useState<{id:string;title:string}[]>([]),[error,setError]=useState('');
 useEffect(()=>{if(!account)return;const c=new AbortController();void api<{items:{id:string;title:string}[]}>('/code-library/event-sources?category=message&account_id='+account,undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setFolders(v.items);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[account]);
 const options=[['important','Wichtig markieren'],['read','Als gelesen markieren'],['unread','Als ungelesen markieren'],['label','Label hinzufügen'],['move','In Mailordner verschieben'],['snooze','Später vorlegen'],['reply','Antwortentwurf vorbereiten'],['attachments','Anhänge in Drive ablegen'],['project','Im Projekt verknüpfen']];
 return <><label>{tr('Mailaktion')}<select value={value.action||'important'} onChange={e=>change({action:e.target.value,...(e.target.value==='snooze'?{minutes:60}:e.target.value==='label'?{label:''}:e.target.value==='move'?{folder:''}:e.target.value==='project'?{project_id:'',revision:0}:{})})}>{options.map(([id,title])=><option key={id} value={id}>{tr(title)}</option>)}</select></label>
 {value.action==='label'&&<label>{tr('Label')}<input required maxLength={100} value={value.label||''} onChange={e=>change({...value,label:e.target.value})}/></label>}
 {value.action==='move'&&<label>{tr('Zielordner')}<select required value={value.folder||''} onChange={e=>change({...value,folder:e.target.value})}><option value="">{tr('Ordner auswählen')}</option>{folders.map(f=><option key={f.id} value={f.id}>{f.title}</option>)}</select></label>}
 {value.action==='snooze'&&<label>{tr('In wie vielen Minuten?')}<input type="number" required min={1} max={43200} value={value.minutes||60} onChange={e=>change({...value,minutes:Number(e.target.value)})}/></label>}
 {value.action==='project'&&<label>{tr('Projekt')}<select required value={value.project_id||''} onChange={e=>{const id=e.target.value;chosen.current=id;const selected=projects.find(p=>p.id===id);change({...value,project_id:id,revision:selected?.revision||0});if(id&&!selected?.revision)void api<{project:{revision:number}}>('/project-collections/'+id).then(p=>{if(chosen.current===id)change({...value,project_id:id,revision:p.project.revision});}).catch(e=>setError(e.message));}}><option value="">{tr('Projekt auswählen')}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>}
 {value.action==='reply'&&<p className="muted">{tr('Das vorherige Ergebnis wird zum Antwortentwurf. Es wird keine Mail versendet.')}</p>}
 {error&&<p role="alert">{error}</p>}</>;
}
