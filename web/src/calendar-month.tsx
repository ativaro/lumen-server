import {useLayoutEffect,useRef} from "react";
import { tr,locale } from "./i18n";
import {calendarDay,shiftCalendarDay,calendarOverlaps,type CalendarEntry} from "./calendar-layout";
export {calendarDay,shiftCalendarDay,calendarInput,calendarOverlaps,type CalendarEntry} from "./calendar-layout";
export const calendarTime=(text:string)=>text.length===10?tr("Ganztägig"):new Date(text).toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit"});
export const calendarDateTime=(text:string)=>new Date(text.length===10?text+'T12:00':text).toLocaleString(locale(),{dateStyle:'medium',...(text.length>10?{timeStyle:'short'}:{})});
export function CalendarMonth({events,month,selected,onSelect,onCreate,weekStart="monday"}:{events:CalendarEntry[];month:Date;selected:string;onSelect:(key:string,keyboard?:boolean)=>void;onCreate?:(key:string)=>void;weekStart?:"monday"|"sunday"}){
  const grid=useRef<HTMLDivElement>(null),focusPending=useRef(false);
  useLayoutEffect(()=>{if(focusPending.current){grid.current?.querySelector<HTMLButtonElement>('[data-day="'+selected+'"]')?.focus();focusPending.current=false;}},[selected,month]);
  const offset=weekStart==="monday"?(month.getDay()+6)%7:month.getDay();
  const first=calendarDay(new Date(month.getFullYear(),month.getMonth(),1-offset)),last=calendarDay(new Date(month.getFullYear(),month.getMonth(),43-offset));
  const focusDay=selected>=first&&selected<last?selected:calendarDay(month);
  return <div ref={grid} className="li-month-grid" aria-label={month.toLocaleDateString(locale(),{month:"long",year:"numeric"})}>
    {(weekStart==="monday"?["Mo","Di","Mi","Do","Fr","Sa","So"]:["So","Mo","Di","Mi","Do","Fr","Sa"]).map(d=><span className="li-weekday" key={d}>{tr(d)}</span>)}
    {Array.from({length:42},(_,n)=>{const date=new Date(month.getFullYear(),month.getMonth(),1-offset+n),key=calendarDay(date),entries=events.filter(e=>calendarOverlaps(e,key));return <button key={key} title={onCreate?tr("Doppelklick oder Umschalt+Enter: Termin erstellen"):undefined} className={"li-day "+(date.getMonth()!==month.getMonth()?"outside":"")} aria-label={date.toLocaleDateString(locale())+" · "+(entries.map(e=>e.title).join(", ")||tr("Keine Termine"))} aria-current={key===calendarDay(new Date())?"date":undefined} data-day={key} tabIndex={key===focusDay?0:-1} onKeyDown={event=>{if(event.key==="Enter"&&event.shiftKey&&onCreate){event.preventDefault();onCreate(key);return;}const movement:Record<string,number>={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7};if(event.key in movement){event.preventDefault();const next=shiftCalendarDay(key,movement[event.key]);focusPending.current=true;onSelect(next,true);}}} aria-pressed={selected===key} onDoubleClick={()=>onCreate?.(key)} onClick={()=>onSelect(key)}><span>{date.getDate()}</span>{entries.slice(0,2).map((e,i)=><small key={i} style={e.color?{borderLeft:"2px solid "+e.color,paddingLeft:4}:undefined}><time>{calendarTime(e.start)}</time><span>{e.title}</span></small>)}{!!entries.length&&<span className="li-day-count">{entries.length} ·</span>}</button>;})}
  </div>;
}
