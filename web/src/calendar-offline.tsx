import { tr, locale } from "./i18n";
import {useEffect,useRef,useState} from 'react';
import {api,setCsrf} from './api';
import {calendarDateTime} from './calendar-month';
import {calendarInput,movedEnd,shiftCalendarDay} from './calendar-layout';
import {offlineActive,saveOfflineCalendar,saveOfflineCalendarDraft,type OfflineManifest} from './inbox-offline-store';
import {ownCalendar,syncOfflineCalendar,type OfflineCalendar,type OfflineCalendarDraft} from './calendar-offline-sync';
import {meetingMoves,movesMeeting} from './calendar-proposal';
import type {Appointment} from './calendar';
import type {CalendarInfo} from './calendar-sharing';

export function CalendarOfflineCapture({userId,calendars,events,start,end,zone,disabled,onSetup}:{userId?:string;calendars:CalendarInfo[];events:Appointment[];start:string;end:string;zone:string;disabled:boolean;onSetup?:()=>void}){
 const [busy,setBusy]=useState(false),[status,setStatus]=useState(''),[review,setReview]=useState(false),dialog=useRef<HTMLDialogElement>(null);
 useEffect(()=>{if(review)dialog.current?.showModal();},[review]);
 if(!userId)return null;
 async function save(){
  if(!offlineActive(userId)){onSetup?.();setStatus('Zuerst den verschlüsselten Offlinebereich entsperren. Danach diesen Zeitraum auswählen.');return;}
  setReview(true);
 }
 async function copy(){
  setBusy(true);setStatus('');try{if(!await saveOfflineCalendar(userId!,{calendars,events,start,end,zone,cached:Date.now()}))throw Error('Offlinebereich ist gesperrt.');setStatus('Zeitraum verschlüsselt gespeichert.');setReview(false);}catch(e){setStatus((e as Error).message);}finally{setBusy(false);}
 }
 return <span className="li-calendar-offline"><button disabled={disabled||busy||!calendars.length} onClick={()=>void save()}>{tr("Zeitraum offline speichern")}</button>{review&&<dialog ref={dialog} className="li-offline-dialog" aria-label={tr("Kalenderzeitraum offline behalten")} onCancel={e=>{e.preventDefault();if(!busy)setReview(false);}}><h2>{tr("Kalenderzeitraum offline behalten")}</h2><p>{calendars.map(row=>row.title).join(', ')} · {start}{tr(" bis ")}{shiftCalendarDay(end,-1)}</p><p>{tr("Verschlüsselte Lesekopie für dieses Gerät, gültig sieben Tage. Aktuelle Rechte können offline nicht geprüft werden. Servertermine bleiben erhalten.")}</p><div className="inline-actions"><button disabled={busy} onClick={()=>setReview(false)}>{tr("Abbrechen")}</button><button disabled={busy} className="primary" onClick={()=>void copy()}>{tr("Verschlüsselte Kopie speichern")}</button></div></dialog>}{status&&<span role="status">{tr(status)} {offlineActive(userId)&&<a href="/inbox-offline.html" target="_blank" rel="noreferrer">{tr("Offline öffnen")}</a>}</span>}</span>;
}

export function OfflineCalendarAgenda({copy,create}:{copy:OfflineCalendar;create:(calendar:CalendarInfo,event?:Appointment)=>void}){
 const events=copy.events.slice().sort((a,b)=>a.start.localeCompare(b.start)||a.title.localeCompare(b.title));
 return <section><h2>{tr("Kalender · gespeicherter Zeitraum")}</h2><p>{calendarDateTime(copy.start)} – {calendarDateTime(shiftCalendarDay(copy.end,-1))}</p><p className="muted">{tr("Kopie vom ")}{new Date(copy.cached).toLocaleString(locale())}{tr(". Kein aktueller Rechte- oder Verfügbarkeitsnachweis. Änderungen bleiben eigene Entwürfe bis zur Prüfung online.")}</p>
 {copy.calendars.map(calendar=><div key={calendar.id} className="inline-actions"><strong>{calendar.title}</strong>{['owner','editor'].includes(calendar.role)&&<button onClick={()=>create(calendar)}>{tr("Neuer lokaler Termin")}</button>}</div>)}
 <div className="li-agenda">{events.map(event=>{const calendar=copy.calendars.find(c=>c.id===event.calendar_id);return <article className="li-event" key={event.calendar_id+':'+event.id+':'+(event.occurrence_key||event.start)}><div><strong>{event.title}</strong><p>{calendarDateTime(event.start)} – {calendarDateTime(event.end.length===10?shiftCalendarDay(event.end,-1):event.end)} · {calendar?.title}</p><p>{event.location}</p><div className="inbox-body">{event.description}</div>{calendar&&['owner','editor'].includes(calendar.role)&&(!event.repeat||event.repeat==='none')&&!event.external?.readonly&&<button onClick={()=>create(calendar,event)}>{tr("Lokal bearbeiten")}</button>}{event.repeat&&event.repeat!=='none'&&<small>{tr("Serien mit ihrem Änderungsumfang online bearbeiten.")}</small>}</div></article>;})}{!events.length&&<p>{tr("Keine Termine in dieser gespeicherten Auswahl. Andere Kalender und Zeiten sind damit nicht geprüft.")}</p>}</div></section>;
}

export function OfflineCalendarEditor({value,manifest,update,writing}:{value:OfflineCalendarDraft;manifest:OfflineManifest;update:(value:OfflineCalendarDraft)=>void;writing:(busy:boolean)=>void}){
 const [local,setLocal]=useState(value),[busy,setBusy]=useState(false),[status,setStatus]=useState('Lokal verschlüsselt gespeichert'),[error,setError]=useState('');
 const saved=useRef(JSON.stringify(value)),latest=useRef(value),alive=useRef(true),kept=useRef(0);latest.current=local;
 useEffect(()=>{const leave=(event:BeforeUnloadEvent)=>{if(saved.current!==JSON.stringify(latest.current)){event.preventDefault();event.returnValue='';}};window.addEventListener('beforeunload',leave);return()=>{alive.current=false;window.removeEventListener('beforeunload',leave);writing(false);};},[]);
 async function persist(next:OfflineCalendarDraft){if(!await saveOfflineCalendarDraft(manifest.user,next))throw Error('Offlinebereich ist gesperrt.');saved.current=JSON.stringify(next);update(next);}
 useEffect(()=>{if(saved.current===JSON.stringify(local))return;writing(true);setStatus('Wird verschlüsselt …');const timer=setTimeout(()=>void persist(local).then(()=>{if(alive.current)setStatus('Lokal verschlüsselt gespeichert');}).catch(e=>{if(alive.current)setError(e.message);}).finally(()=>{if(alive.current&&latest.current===local)writing(false);}),250);return()=>clearTimeout(timer);},[local]);
 function change(patch:Partial<Appointment>){writing(true);setError('');setLocal(old=>({...old,event:{...old.event,...patch},updated:Date.now()}));}
 const own=ownCalendar(local.calendar);
 async function sync(){setBusy(true);writing(true);setError('');const submitted={...latest.current,submitted:true};try{
   await persist(submitted);setLocal(submitted);
   const result=await syncOfflineCalendar(manifest,submitted,api,setCsrf),next={...submitted,...own?{saved:true}:{proposal:result.id}};await persist(next);setLocal(next);setStatus(own?'Termin gespeichert.':'Zur persönlichen Prüfung übertragen. Kein Termin automatisch geändert.');
  }catch(e){setError((e as Error).message);const status=(e as Error&{status?:number}).status;if((e as Error&{safeToEdit?:boolean}).safeToEdit||status&&status>=400&&status<500){const retained={...submitted,submitted:false};await persist(retained).catch(()=>{});setLocal(retained);}}
  finally{setBusy(false);writing(false);}
 }
 const event=local.event,allDay=event.start.length===10,locked=busy||local.submitted,done=local.saved||!!local.proposal;
 return <section className="li-compose li-compose-focus"><h2>{tr("Lokaler Terminentwurf")}</h2><p className="muted">{local.calendar.title} · {event.timezone||'UTC'}{tr(own?". Beim Speichern werden Anmeldung, aktuelle Rechte und Originalversion erneut geprüft.":". Beim Übertragen werden Anmeldung, aktuelle Rechte und Originalversion erneut geprüft. Die endgültige Freigabe erfolgt in Inbox.")}</p>
 {own&&local.original?.can_move_meeting&&!allDay&&movesMeeting(local.original.start,{start:calendarInput(event.start,event.timezone),timezone:event.timezone})&&<p className="li-notice">{meetingMoves()}</p>}
 <fieldset disabled={locked}><label>{tr("Titel")}<input required maxLength={local.calendar.source&&local.calendar.source!=='native'?500:200} value={event.title} onChange={e=>change({title:e.target.value})}/></label><div className="li-fields"><label>{tr("Beginn")}<input required type={allDay?'date':'datetime-local'} value={calendarInput(event.start,event.timezone)} onChange={e=>change({start:e.target.value,end:movedEnd(calendarInput(event.start,event.timezone),calendarInput(event.end,event.timezone),e.target.value,kept)})}/></label><label>{allDay?tr('Letzter Tag'):tr('Ende')}<input required type={allDay?'date':'datetime-local'} value={allDay?shiftCalendarDay(event.end,-1):calendarInput(event.end,event.timezone)} onChange={e=>change({end:allDay?shiftCalendarDay(e.target.value,1):e.target.value})}/></label></div><label>{tr("Ort")}<input maxLength={500} value={event.location} onChange={e=>change({location:e.target.value})}/></label><label>{tr("Notiz")}<textarea rows={8} maxLength={12000} value={event.description} onChange={e=>change({description:e.target.value})}/></label></fieldset>
 <footer className="li-compose-footer"><span role="status">{tr(status)}</span>{!done&&<button disabled={busy||!event.title.trim()} onClick={()=>void sync()}>{busy?tr('Wird geprüft …'):local.submitted?tr('Denselben Abgleich erneut prüfen'):tr(own?'Im Kalender speichern':'Zur Prüfung übertragen')}</button>}</footer>
 {local.submitted&&!done&&<p className="li-notice">{tr(own?"Die letzte Anfrage kann den Termin bereits gespeichert haben. Derselbe Abgleich verwendet dieselbe Kennung; eigene Eingaben bleiben bis zur Klärung erhalten.":"Die letzte Anfrage kann bereits einen Vorschlag erzeugt haben. Derselbe Abgleich verwendet dieselbe Kennung; eigene Eingaben bleiben bis zur Klärung erhalten.")}</p>}{local.submitted&&<a href={'/?app=inbox&calendar='+local.calendar.id}>{tr(own?"Kalender öffnen":"Vorschläge im verbundenen Kalender prüfen")}</a>}{error&&<p className="error" role="alert">{tr(error)}{tr(" Der lokale Entwurf bleibt erhalten.")}</p>}</section>;
}
