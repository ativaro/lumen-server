import {tr} from './i18n';
import {shiftCalendarDay} from './calendar-layout';

export type Recurrence={interval:number;weekdays:number[];count:number|null;until:string|null};
export const emptyRecurrence=():Recurrence=>({interval:1,weekdays:[],count:null,until:null});
export function CalendarRecurrence({repeat,value,start,onChange}:{repeat:string;value:Recurrence;start:string;onChange:(value:Recurrence)=>void}){
  const end=value.count!==null?'count':value.until?'until':'never',weekdays=value.weekdays.length?value.weekdays:[(new Date(start.slice(0,10)+'T12:00').getDay()+6)%7];
  return <div className="li-recurrence">
    <div className="li-fields"><label>{tr('Alle')}<input type="number" min={1} max={366} required value={value.interval} onChange={e=>onChange({...value,interval:Number(e.target.value)})}/><small>{tr(repeat==='daily'?'Tage':repeat==='weekly'?'Wochen':repeat==='monthly'?'Monate':'Jahre')}</small></label><label>{tr('Serie endet')}<select value={end} onChange={e=>onChange({...value,count:e.target.value==='count'?10:null,until:e.target.value==='until'?shiftCalendarDay(start.slice(0,10),30):null})}><option value="never">{tr('Ohne Enddatum')}</option><option value="count">{tr('Nach einer Anzahl')}</option><option value="until">{tr('An einem Datum')}</option></select></label></div>
    {repeat==='weekly'&&<fieldset className="li-weekdays"><legend>{tr('Wochentage')}</legend>{['Mo','Di','Mi','Do','Fr','Sa','So'].map((name,day)=><label className="check" key={day}><input type="checkbox" checked={weekdays.includes(day)} onChange={e=>{const next=e.target.checked?[...weekdays,day]:weekdays.filter(value=>value!==day);if(next.length)onChange({...value,weekdays:next.sort()});}}/>{tr(name)}</label>)}</fieldset>}
    {end==='count'&&<label>{tr('Anzahl Termine')}<input type="number" min={1} max={10000} required value={value.count??10} onChange={e=>onChange({...value,count:Number(e.target.value)})}/></label>}
    {end==='until'&&<label>{tr('Letztes Seriendatum')}<input type="date" required min={start.slice(0,10)} value={value.until||''} onChange={e=>onChange({...value,until:e.target.value})}/></label>}
    <p className="muted">{tr('Nicht vorhandene Monatsdaten oder Uhrzeiten werden übersprungen. Doppelte Uhrzeiten verwenden das erste Vorkommen.')}</p>
  </div>;
}
