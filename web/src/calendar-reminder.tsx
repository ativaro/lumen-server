import {useState} from 'react';
import {tr} from './i18n';

const presets=[[0,'Keine'],[5,'5 Minuten vorher'],[15,'15 Minuten vorher'],[30,'30 Minuten vorher'],[60,'1 Stunde vorher'],[1440,'1 Tag vorher'],[10080,'1 Woche vorher']] as const;
export function CalendarReminder({minutes,onChange,disabled=false}:{disabled?:boolean;minutes:number;onChange:(minutes:number)=>void}){
  const [custom,setCustom]=useState(!presets.some(([value])=>value===minutes));
  return <div><label>{tr('Erinnerung')}<select disabled={disabled} value={custom?'custom':minutes} onChange={e=>{const next=e.target.value;setCustom(next==='custom');onChange(next==='custom'?minutes||10:Number(next));}}>{presets.map(([value,title])=><option key={value} value={value}>{tr(title)}</option>)}<option value="custom">{tr('Eigene Vorlaufzeit')}</option></select></label>{custom&&<label>{tr('Minuten vorher')}<input disabled={disabled} type="number" min={1} max={43200} step={1} required value={minutes||''} onChange={e=>onChange(Number(e.target.value))}/><small>{tr('Bis zu 30 Tage im Voraus.')}</small></label>}</div>;
}
