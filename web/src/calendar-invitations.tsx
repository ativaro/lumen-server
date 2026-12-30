import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {MailDraft} from './inbox-composer';
import type {InboxAccount} from './inbox-accounts';
import {InboxRecipient} from './inbox-recipient';
import {recipientEmail,recipientParts} from './mail-address';
import {calendarDateTime,shiftCalendarDay} from './calendar-month';

export function CalendarAttendees({value,onChange,disabled}:{value:string[];onChange:(value:string[])=>void;disabled:boolean}){
  const [text,setText]=useState(value.length?value.join(', ')+', ':'');
  return <div><span>{tr('Teilnehmende')}</span><InboxRecipient value={text} disabled={disabled} label={tr('Teilnehmende')} change={next=>{setText(next);const parsed=recipientParts(next);onChange([...parsed.parts.map(row=>row.email),...(parsed.tail.trim()?[recipientEmail(parsed.tail)||parsed.tail.trim()]:[])]);}}/></div>;
}

export function CalendarInvitation({calendar,event,revision,invited,onCompose,disabled,expanded=false}:{calendar:string;event:string;revision:number;invited:boolean;onCompose:(draft:MailDraft)=>void;disabled:boolean;expanded?:boolean}){
  const [accounts,setAccounts]=useState<InboxAccount[]>([]),[account,setAccount]=useState(''),[method,setMethod]=useState(invited?'REPLY':'REQUEST'),[status,setStatus]=useState('ACCEPTED'),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const operation=useRef(crypto.randomUUID());
  useEffect(()=>{const c=new AbortController();void api<InboxAccount[]>('/inbox/accounts',undefined,undefined,c.signal).then(rows=>{if(!c.signal.aborted){setAccounts(rows);setAccount(rows[0]?.id||'');}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
  useEffect(()=>{operation.current=crypto.randomUUID();},[account,method,status,revision]);
  return <details open={expanded||undefined} className="li-calendar-invitation"><summary>{tr(invited?'Auf Einladung antworten':'Personen einladen')}</summary>
    <p className="muted">{tr('Erst im Mail-Schreibplatz prüfen; verschickt wird erst, wenn du dort auf Senden drückst. Der Kalender verschickt nichts automatisch.')}</p>
    {!accounts.length?<a href="?app=inbox&area=accounts">{tr('Mailkonto verbinden')}</a>:<div className="li-fields"><label>{tr('Absender')}<select disabled={busy||disabled} value={account} onChange={e=>setAccount(e.target.value)}>{accounts.map(row=><option key={row.id} value={row.id}>{row.address}</option>)}</select></label><label>{tr('Nachricht')}<select disabled={busy||disabled} value={method} onChange={e=>setMethod(e.target.value)}>{invited?<option value="REPLY">{tr('Antwort')}</option>:<><option value="REQUEST">{tr('Einladung / Aktualisierung')}</option><option value="CANCEL">{tr('Absage')}</option></>}</select></label>{method==='REPLY'&&<label>{tr('Antwort')}<select value={status} disabled={busy||disabled} onChange={e=>setStatus(e.target.value)}><option value="ACCEPTED">{tr('Zusage')}</option><option value="TENTATIVE">{tr('Vielleicht')}</option><option value="DECLINED">{tr('Absage')}</option></select></label>}</div>}
    {error&&<p role="alert" className="error">{error}</p>}
    <button type="button" disabled={disabled||busy||!account} onClick={()=>{setBusy(true);setError('');void api<MailDraft>('/calendar/local/'+calendar+'/events/'+event+'/invitation',{id:operation.current,account_id:account,revision,method,status}).then(onCompose).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>{tr(busy?'Wird vorbereitet …':'Im Schreibplatz prüfen')}</button>
  </details>;
}

type Preview={uid:string;organizer:string|null;method:string;sequence:number;response?:{email:string;status:string};event:{title:string;start:string;end:string;attendees:string[]}|null};
export function CalendarImport({calendars,updated,event,disabled=false}:{disabled?:boolean;calendars:{id:string;title:string}[];updated:()=>void;event?:{id:string;calendar_id:string;revision:number}}){
  const [open,setOpen]=useState(false),[calendar,setCalendar]=useState(event?.calendar_id||calendars[0]?.id||''),[raw,setRaw]=useState(''),[preview,setPreview]=useState<Preview|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const identity=useRef(crypto.randomUUID());
  return <details open={open} onToggle={e=>setOpen(e.currentTarget.open)}><summary>{tr(event?'ICS-Aktualisierung prüfen':'Einladung / ICS öffnen')}</summary>
    <p className="muted">{tr('Datei nur prüfen. Übernommen wird sie erst, wenn du es erlaubst; UID und Original bleiben erhalten. Eine Absenderangabe allein beweist nicht die Echtheit.')}</p>
    {disabled&&<p>{tr('Zuerst eigene Änderungen speichern oder verwerfen.')}</p>}
    <input type="file" accept=".ics,text/calendar" aria-label={tr('ICS-Datei')} disabled={busy||disabled} onChange={e=>{const file=e.target.files?.[0];if(!file)return;setError('');setPreview(null);setRaw('');if(file.size>262144){setError(tr('ICS-Dateien bis 256 KiB öffnen.'));return;}setBusy(true);void file.text().then(async ics=>{const result=await api<Preview>('/calendar/invitations/preview',{ics});setRaw(ics);setPreview(result);}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}/>
    {preview&&<><h3>{preview.event?.title||tr(preview.method==='CANCEL'?'Abgesagter Termin':'Teilnehmerantwort')}</h3>{preview.event&&<p>{calendarDateTime(preview.event.start)} – {calendarDateTime(preview.event.end.length===10?shiftCalendarDay(preview.event.end,-1):preview.event.end)}</p>}<p>{preview.organizer||tr('Ohne Organisator')} · {preview.method} · {tr('Stand')} {preview.sequence}</p><p>{preview.event?.attendees.join(', ')||preview.response&&preview.response.email+' · '+preview.response.status}</p>{!event&&<label>{tr('Kalender')}<select value={calendar} onChange={e=>setCalendar(e.target.value)}>{calendars.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>}<button disabled={disabled||busy||!calendar||preview.method==='REPLY'&&!event} type="button" onClick={()=>{setBusy(true);setError('');void api('/calendar/local/'+calendar+'/invitations',{id:event?.id||identity.current,revision:event?.revision||0,ics:raw}).then(()=>{if(!event)identity.current=crypto.randomUUID();setPreview(null);setRaw('');setOpen(false);updated();}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>{tr(event?'Aktualisierung übernehmen':'In Kalender übernehmen')}</button>{preview.method==='REPLY'&&!event&&<p>{tr('Den zugehörigen eigenen Termin öffnen und dort die Antwort zuordnen.')}</p>}</>}
    {busy&&<p role="status">{tr('Datei wird geprüft …')}</p>}{error&&<p role="alert" className="error">{error}</p>}
  </details>;
}
