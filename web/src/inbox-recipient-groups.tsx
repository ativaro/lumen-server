import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {InboxPreferencesValue} from './inbox-preferences';

export function InboxRecipientGroups({canCreate,onDirty,expanded=false}:{canCreate:boolean;onDirty:(dirty:boolean)=>void;expanded?:boolean}){
 const [prefs,setPrefs]=useState<InboxPreferencesValue|null>(null),[baseline,setBaseline]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[notice,setNotice]=useState('');
 const dirty=!!prefs&&JSON.stringify(prefs)!==baseline;
 useEffect(()=>{const c=new AbortController();void api<InboxPreferencesValue>('/inbox/preferences',undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted){setPrefs(value);setBaseline(JSON.stringify(value));}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
 useEffect(()=>{onDirty(dirty);return()=>onDirty(false);},[dirty,onDirty]);
 return <details open={expanded||undefined} className="li-form-section li-recipient-groups"><summary>{tr('Empfängergruppen')}</summary><p className="muted">{tr('Eine Gruppe einfügen, jede Adresse vor dem Senden einzeln prüfen. Gruppen sind nur für dich sichtbar.')}</p>
 {error&&<p role="alert" className="error">{error}</p>}{notice&&<p role="status">{notice}</p>}
 {prefs&&<form onSubmit={e=>{e.preventDefault();if(busy)return;setBusy(true);setError('');void api<InboxPreferencesValue>('/inbox/preferences',prefs,'PUT').then(value=>{setPrefs(value);setBaseline(JSON.stringify(value));setNotice(tr('Gruppen gespeichert.'));}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}><fieldset disabled={!canCreate||busy}>
 {(prefs.recipient_groups||[]).map((group,index)=><div className="li-template" key={index}><label>{tr('Gruppenname')}<input required maxLength={100} value={group.name} onChange={e=>setPrefs({...prefs,recipient_groups:prefs.recipient_groups!.map((v,i)=>i===index?{...v,name:e.target.value}:v)})}/></label><label>{tr('E-Mail-Adressen, mit Komma getrennt')}<input required type="email" multiple value={group.emails.join(',')} onChange={e=>setPrefs({...prefs,recipient_groups:prefs.recipient_groups!.map((v,i)=>i===index?{...v,emails:e.target.value.split(',').map(value=>value.trim())}:v)})}/></label><button type="button" onClick={()=>setPrefs({...prefs,recipient_groups:prefs.recipient_groups!.filter((_,i)=>i!==index)})}>{tr('Gruppe entfernen')}</button></div>)}
 <div className="inline-actions"><button type="button" disabled={(prefs.recipient_groups||[]).length>=30} onClick={()=>setPrefs({...prefs,recipient_groups:[...(prefs.recipient_groups||[]),{name:'',emails:['']}]})}>{tr('Gruppe hinzufügen')}</button><button className="primary" disabled={!dirty}>{tr('Gruppen speichern')}</button><button type="button" disabled={!dirty} onClick={()=>{setPrefs(JSON.parse(baseline));setError('');}}>{tr('Änderungen verwerfen')}</button></div>
 </fieldset></form>}
 </details>;
}
