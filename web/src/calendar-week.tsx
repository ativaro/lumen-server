import {calendarTime} from './calendar-month';
import {useEffect,useRef} from 'react';
import {tr,locale} from './i18n';
import {calendarDay,calendarWeekStart,shiftCalendarDay,calendarIdentity,calendarLanes,calendarOverlaps,type CalendarEntry} from './calendar-layout';

export function CalendarWeek<T extends CalendarEntry>({events,selected,weekStart,view,onSelect,onOpen,onSlot,onMove,canEdit}:{events:T[];selected:string;weekStart:'monday'|'sunday';view:'day'|'week';onSelect:(key:string)=>void;onOpen:(event:T)=>void;onSlot:(key:string,minutes?:number)=>void;onMove:(event:T,key:string,minutes:number)=>void;canEdit:(event:T)=>boolean}){
  const scroll=useRef<HTMLDivElement>(null);
  useEffect(()=>{if(scroll.current)scroll.current.scrollTop=8*64;},[selected,view]);
  const zone=Intl.DateTimeFormat().resolvedOptions().timeZone;
  const start=view==='day'?selected:calendarWeekStart(selected,weekStart),days=Array.from({length:view==='day'?1:7},(_,i)=>shiftCalendarDay(start,i));
  return <section className={'li-time-calendar '+(view==='day'?'li-time-single':'')} aria-label={tr(view==='day'?'Tagesansicht':'Wochenansicht')}>
    <div className="li-time-head"><span className="muted" title={zone}>{zone.replaceAll("/","/\u200b")}</span>{days.map(key=><button key={key} aria-pressed={selected===key} title={tr("Umschalt+Enter: Termin erstellen")} onKeyDown={e=>{if(e.key==="Enter"&&e.shiftKey){e.preventDefault();onSlot(key);}}} onClick={()=>onSelect(key)}>{new Date(key+'T12:00').toLocaleDateString(locale(),{weekday:'short',day:'numeric',month:'short'})}{key===calendarDay(new Date())&&<small>{tr('Heute')}</small>}</button>)}</div>
    <div className="li-time-all"><span>{tr('Ganztägig')}</span>{days.map(key=><div key={key} data-selected={selected===key}>{events.filter(e=>e.start.length===10&&calendarOverlaps(e,key)).map(e=><button key={calendarIdentity(e)} style={{borderLeftColor:e.color}} onClick={()=>onOpen(e)}>{e.title}</button>)}</div>)}</div>
    <div className="li-time-scroll" ref={scroll} tabIndex={0} aria-label={tr('Stundenraster')}><div className="li-time-hours" aria-hidden="true">{Array.from({length:24},(_,hour)=><span key={hour}>{String(hour).padStart(2,'0')}:00</span>)}</div>{days.map(key=>{
      const entries=calendarLanes(events,key),groups=[...new Set(entries.filter(e=>e.lanes>3).map(e=>e.group))];
      return <div className="li-time-day" onDoubleClick={e=>{if(e.target!==e.currentTarget)return;const minutes=Math.max(0,Math.min(1425,Math.floor((e.clientY-e.currentTarget.getBoundingClientRect().top)/64*4)*15));onSlot(key,minutes);}} onDragOver={e=>{if(e.dataTransfer.types.includes('application/x-lumen-calendar-event'))e.preventDefault();}} onDrop={e=>{const event=events.find(event=>calendarIdentity(event)===e.dataTransfer.getData('application/x-lumen-calendar-event'));if(!event||!canEdit(event))return;e.preventDefault();const minutes=Math.max(0,Math.min(1425,Math.floor((e.clientY-e.currentTarget.getBoundingClientRect().top)/64*4)*15));onMove(event,key,minutes);}} key={key} data-selected={selected===key} aria-label={new Date(key+'T12:00').toLocaleDateString(locale())}>
        {entries.filter(e=>e.lanes<=3).map(row=><button key={calendarIdentity(row.event)} className="li-time-event" draggable={canEdit(row.event)} onDragStart={e=>e.dataTransfer.setData('application/x-lumen-calendar-event',calendarIdentity(row.event))} style={{top:row.start/60*64,height:Math.max(28,(row.end-row.start)/60*64),left:`${row.lane/row.lanes*100}%`,width:`${100/row.lanes}%`,borderLeftColor:row.event.color}} onClick={()=>onOpen(row.event)}><time>{calendarTime(row.event.start)}–{calendarTime(row.event.end)}</time><span>{row.event.title}</span></button>)}
        {groups.map(group=>{const rows=entries.filter(e=>e.group===group),first=rows[0];return <details key={group} className="li-time-dense" style={{top:first.start/60*64}}><summary>{calendarTime(first.event.start)} · {rows.length} {tr('Termine gleichzeitig')}</summary><div>{rows.map(row=><button key={calendarIdentity(row.event)} draggable={canEdit(row.event)} onDragStart={e=>e.dataTransfer.setData('application/x-lumen-calendar-event',calendarIdentity(row.event))} onClick={()=>onOpen(row.event)}><time>{calendarTime(row.event.start)}</time>{row.event.title}</button>)}</div></details>;})}
      </div>;
    })}</div>
  </section>;
}
