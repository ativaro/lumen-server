import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
export function CalendarSource({value,change,onPending}:{value:Record<string,any>;change:(value:Record<string,any>)=>void;onPending:(value:boolean)=>void}){
 const trigger=value.trigger||{},latest=useRef(value);latest.current=value;
 const zone=trigger.timezone??(trigger.sample?'UTC':undefined);
 const [calendars,setCalendars]=useState<{id:string;title:string}[]>([]),[samples,setSamples]=useState<{id:string;title:string;config:Record<string,any>}[]>([]),[error,setError]=useState('');
 useEffect(()=>{const c=new AbortController();void api<{items:typeof calendars}>('/code-library/event-sources?category=calendar&unified=true',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setCalendars(v.items);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
 useEffect(()=>{setSamples([]);if(!trigger.calendar_id){onPending(false);return;}const c=new AbortController();onPending(true);void api<{items:typeof samples}>('/code-library/event-sources?category=calendar&calendar_id='+trigger.calendar_id+(zone?'&timezone='+encodeURIComponent(zone):''),undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted){setSamples(v.items);setError('');onPending(false);}}).catch(e=>{if(!c.signal.aborted){setError(e.message);onPending(false);}});return()=>c.abort();},[trigger.calendar_id,zone]);
 function patch(next:Record<string,any>){change({kind:'calendar',text:'',trigger:{...latest.current.trigger,...next}});}
 return <><label>{tr('Kalender')}<select value={trigger.calendar_id||''} onChange={e=>patch({calendar_id:e.target.value,sample:undefined,account_id:undefined,calendar:undefined})}><option value="">{tr('Kalender auswählen')}</option>{calendars.map(c=><option key={c.id} value={c.id}>{c.title}</option>)}</select></label>
 <label>{tr('Beispieltermin für den Test')}<select value={trigger.sample?trigger.sample.uid+':'+trigger.sample.start:''} onChange={e=>{const sample=samples.find(s=>s.id===e.target.value);if(sample)patch({sample:sample.config.trigger.sample,timezone:zone??sample.config.trigger.timezone});}}><option value="">{tr('Termin auswählen')}</option>{samples.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
 <label>{tr('Ereignis')}<select value={trigger.event||'upcoming'} onChange={e=>patch({event:e.target.value})}><option value="upcoming">{tr('Bevor ein Termin beginnt')}</option><option value="created">{tr('Neuer Termin')}</option><option value="changed">{tr('Termin geändert')}</option></select></label>
 {(trigger.event||'upcoming')==='upcoming'&&<label>{tr('Minuten vor Beginn')}<input type="number" min={0} max={10080} value={trigger.minutes??30} onChange={e=>patch({minutes:Number(e.target.value)})}/></label>}
 {zone&&<p className="muted">{tr('Zeitzone')} · {zone}</p>}
 <p className="muted">{tr('Der Beispieltermin dient zum Prüfen. Nach Aktivierung beobachtet Lumen die Termine dieses Kalenders. Kein Termin wird verändert.')}</p>{error&&<p role="alert">{error}</p>}</>;
}
