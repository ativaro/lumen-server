import {useEffect,useRef,useState} from 'react';
import {ArrowLeft,RotateCcw,Trash2} from 'lucide-react';
import {usePurge} from './purge';
import {api} from './api';
import {tr} from './i18n';
import {calendarDateTime,shiftCalendarDay} from './calendar-month';

type Entry={id:string;calendar_id:string;title:string;start:string;end?:string;revision:number;repeat?:string;occurrence_key?:string};
export function CalendarTrash({calendars,close,updated}:{calendars:{id:string;title:string;role?:string}[];close:()=>void;updated:()=>void}){
  const operations=useRef(new Map<string,string>());
  const [calendar,setCalendar]=useState(calendars[0]?.id||''),[rows,setRows]=useState<Entry[]>([]),[next,setNext]=useState<string|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[reload,setReload]=useState(0);
  const purge=usePurge('calendar',()=>setReload(v=>v+1));
  const hers=calendars.find(row=>row.id===calendar)?.role==='owner';
  function purgeNow(target:{all:true}|{ids:string[]}){setBusy(true);setError('');void purge.ask(target,{calendar}).finally(()=>setBusy(false));}
  useEffect(()=>{if(!calendar)return;const c=new AbortController();setRows([]);setNext(null);setBusy(true);setError('');void api<{items:Entry[];next:string|null}>('/calendar/local/'+calendar+'/trash',undefined,undefined,c.signal).then(page=>{if(!c.signal.aborted){setRows(page.items);setNext(page.next);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setBusy(false);});return()=>c.abort();},[calendar,reload]);
  return <section className="li-editor"><button disabled={busy} onClick={close}><ArrowLeft size={16}/>{tr('Zur Kalenderübersicht')}</button><h2>{tr('Kalender-Papierkorb')}</h2><p className="muted">{tr('Termine mit ihren Serienausnahmen wiederherstellen. Es werden keine Einladungsmails verschickt.')}</p>
    <label>{tr('Kalender')}<select value={calendar} disabled={busy} onChange={e=>setCalendar(e.target.value)}>{calendars.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>
    {hers&&rows.length>0&&<button disabled={busy} onClick={()=>purgeNow({all:true})}><Trash2 size={16}/>{tr('Papierkorb leeren')}</button>}
    {error&&<p role="alert" className="error">{error}</p>}{rows.map(row=><div className="li-row" key={row.id+(row.occurrence_key||'')}><div><strong>{row.title}</strong><p>{calendarDateTime(row.start)}{row.end?" – "+calendarDateTime(row.end.length===10?shiftCalendarDay(row.end,-1):row.end):""}{row.repeat&&row.repeat!=='none'?' · '+tr('Ganze Serie'):''}</p></div><button disabled={busy} onClick={()=>{setBusy(true);setError('');const key=row.id+(row.occurrence_key||'')+row.revision;if(!operations.current.has(key))operations.current.set(key,crypto.randomUUID());void api<{revision?:number;event?:{revision:number}}>('/calendar/local/'+calendar+'/events/'+row.id+(row.occurrence_key?'/occurrence':'/restore'),row.occurrence_key?{revision:row.revision,operation_id:operations.current.get(key),scope:'one',occurrence:row.occurrence_key,action:'restore'}:{revision:row.revision},row.occurrence_key?'PATCH':'POST').then(result=>{setRows(old=>old.filter(item=>item.id!==row.id||item.occurrence_key!==row.occurrence_key).map(item=>item.id===row.id?{...item,revision:result.event?.revision||result.revision||item.revision}:item));updated();}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}><RotateCcw size={16}/>{tr('Wiederherstellen')}</button>{hers&&<button disabled={busy} onClick={()=>purgeNow({ids:[row.occurrence_key?row.id+'/'+row.occurrence_key:row.id]})}><Trash2 size={16}/>{tr('Endgültig löschen')}</button>}</div>)}
    {busy&&<p role="status">{tr('Papierkorb wird aktualisiert …')}</p>}{!busy&&!rows.length&&!error&&<p>{tr('Der Papierkorb ist leer.')}</p>}{next&&<button disabled={busy} onClick={()=>{setBusy(true);setError('');void api<{items:Entry[];next:string|null}>('/calendar/local/'+calendar+'/trash?after='+next).then(page=>{setRows(old=>[...old,...page.items]);setNext(page.next);}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>{tr('Weitere laden')}</button>}
    {purge.dialog}
  </section>;
}
