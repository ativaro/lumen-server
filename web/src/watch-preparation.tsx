import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
export type Preparation={note_collection?:string|null;mail_drafts?:boolean};
export function WatchPreparation({value,change,hasMail}:{value:Preparation;change:(value:Preparation)=>void;hasMail:boolean}){
 const [collections,setCollections]=useState<{name:string;can_write:boolean}[]>([]),[error,setError]=useState('');
 useEffect(()=>{if(value.note_collection==null)return;const controller=new AbortController();api<{name:string;can_write:boolean}[]>('/note-collections',undefined,undefined,controller.signal).then(setCollections).catch(e=>{if(!controller.signal.aborted)setError(e.message)});return()=>controller.abort()},[value.note_collection!=null]);
 return <section className="watch-preparation"><h3>{tr('Das darf Lumen selbst vorbereiten')}</h3><p className="muted">{tr('Optional. Originale bleiben erhalten. Mails werden nie automatisch versendet.')}</p>
  <label className="watch-check"><input type="checkbox" checked={value.note_collection!=null} onChange={e=>change({...value,note_collection:e.target.checked?'':null})}/>{tr('Vorbereitungen in meinen Notes speichern')}</label>
  {value.note_collection!=null&&<label>{tr('Zielsammlung')}<select value={value.note_collection} onChange={e=>change({...value,note_collection:e.target.value})}><option value="">{tr('Ohne Sammlung')}</option>{collections.filter(c=>c.name&&c.can_write).map(c=><option key={c.name} value={c.name}>{c.name}</option>)}</select></label>}
  {error&&<p className="error" role="alert">{error}</p>}
  <label className="watch-check"><input type="checkbox" checked={!!value.mail_drafts} disabled={!hasMail&&!value.mail_drafts} onChange={e=>change({...value,mail_drafts:e.target.checked})}/>{tr('Antwortentwürfe für ausgewählte Mails vorbereiten')}</label>
  {!hasMail&&<small className="muted">{tr('Dafür zuerst einen Mailordner als Quelle wählen.')}</small>}
 </section>
}
