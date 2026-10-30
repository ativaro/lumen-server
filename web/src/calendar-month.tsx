import { tr,locale } from "./i18n";
export const calendarDay=(d:Date)=>[d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
export const shiftCalendarDay=(text:string,amount:number)=>{const date=new Date(text+"T12:00");date.setDate(date.getDate()+amount);return calendarDay(date);};
export const calendarInput=(text:string)=>text.length===10?text:new Date(new Date(text).getTime()-new Date(text).getTimezoneOffset()*60000).toISOString().slice(0,16);
export type CalendarEntry={title:string;start:string;end:string;color?:string};
export const calendarOverlaps=(event:CalendarEntry,key:string)=>event.start.length===10?event.start<=key&&event.end>key:new Date(event.start)<new Date(shiftCalendarDay(key,1)+"T00:00")&&new Date(event.end)>new Date(key+"T00:00");
export const calendarTime=(text:string)=>text.length===10?tr("Ganztägig"):new Date(text).toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit"});
export function CalendarMonth({events,month,selected,onSelect,weekStart="monday"}:{events:CalendarEntry[];month:Date;selected:string;onSelect:(key:string)=>void;weekStart?:"monday"|"sunday"}){
  const offset=weekStart==="monday"?(month.getDay()+6)%7:month.getDay();
  return <div className="li-month-grid" aria-label={month.toLocaleDateString(locale(),{month:"long",year:"numeric"})}>
    {(weekStart==="monday"?["Mo","Di","Mi","Do","Fr","Sa","So"]:["So","Mo","Di","Mi","Do","Fr","Sa"]).map(d=><span className="li-weekday" key={d}>{tr(d)}</span>)}
    {Array.from({length:42},(_,n)=>{const date=new Date(month.getFullYear(),month.getMonth(),1-offset+n),key=calendarDay(date),entries=events.filter(e=>calendarOverlaps(e,key));return <button key={key} className={"li-day "+(date.getMonth()!==month.getMonth()?"outside":"")} aria-label={date.toLocaleDateString(locale())+" · "+(entries.map(e=>e.title).join(", ")||tr("Keine Termine"))} aria-pressed={selected===key} onClick={()=>onSelect(key)}><span>{date.getDate()}</span>{entries.slice(0,2).map((e,i)=><small key={i} style={e.color?{borderLeft:"2px solid "+e.color,paddingLeft:4}:undefined}><time>{calendarTime(e.start)}</time><span>{e.title}</span></small>)}{!!entries.length&&<span className="li-day-count">{entries.length} ·</span>}</button>;})}
  </div>;
}
