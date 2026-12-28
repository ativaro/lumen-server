import { accountDate } from "./account-zone.ts";
import {useEffect,useState} from 'react';
import {api} from './api';
import {tr,locale,wallTime} from './i18n';
import type {Flow} from './code-flow-editor';
export type Clock={kind:'manual'|'once'|'daily'|'weekly'|'monthly'|'interval';time:string;date:string;days:number[];month_day:number;minutes:number};
export const defaultClock=():Clock=>({kind:'weekly',time:'09:00',date:accountDate(),days:[0],month_day:1,minutes:60});
/** The beat as the routines say it: „Alle 15 Minuten“, in English „Every 15 minutes“. */
const every=(minutes:number)=>tr('Alle {0} Minuten').replace('{0}',String(minutes));
export function clockLabel(flow:Flow){const c=flow.clock;if(!c)return flow.trigger==='interval'?every(flow.minutes):flow.cron+' · '+flow.timezone;
 if(c.kind==='manual')return tr('Manuell starten');if(c.kind==='interval')return every(c.minutes);return tr({once:'Einmalig',daily:'Täglich',weekly:'Wöchentlich',monthly:'Monatlich'}[c.kind])+' · '+(c.kind==='once'&&c.date?new Date(c.date).toLocaleDateString(locale(),{timeZone:'UTC',dateStyle:'medium'})+' · ':c.kind==='monthly'?c.month_day+'. · ':c.kind==='weekly'?c.days.map(i=>tr(['Mo','Di','Mi','Do','Fr','Sa','So'][i])).join(', ')+' · ':'')+wallTime(c.time)+' · '+flow.timezone;}
function dateLabel(value:string,zone:string){try{return new Date(value).toLocaleString(locale(),{timeZone:zone});}catch{return new Date(value).toISOString();}}
export function ClockEditor({flow,change,disabled=false,automaticOnly=false}:{flow:Flow;change:(flow:Flow)=>void;disabled?:boolean;automaticOnly?:boolean}){
 const c=flow.clock,[dates,setDates]=useState<string[]>([]),[error,setError]=useState(''),[loading,setLoading]=useState(false);
 useEffect(()=>{const controller=new AbortController();setLoading(true);const timer=setTimeout(()=>{void api<{next_runs:string[]}>('/code-library/clock-preview',{clock:flow.clock||null,timezone:flow.timezone,trigger:flow.trigger,minutes:flow.minutes,cron:flow.cron},undefined,controller.signal).then(r=>{if(!controller.signal.aborted){setDates(r.next_runs);setError('');}}).catch(e=>{if(!controller.signal.aborted){setError(e.message);setDates([]);}}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});},200);return()=>{clearTimeout(timer);controller.abort();};},[JSON.stringify(flow.clock),flow.timezone,flow.trigger,flow.minutes,flow.cron]);
 const patch=(p:Partial<Clock>)=>change({...flow,clock:{...(c||defaultClock()),...p}});
 return <div className="lc-clock-layout"><fieldset disabled={disabled}><label>{tr('Wiederholung')}<select value={c?.kind||''} onChange={e=>patch({kind:e.target.value as Clock['kind']})}>{[['manual','Manuell'],['once','Einmalig'],['daily','Täglich'],['weekly','Wöchentlich'],['monthly','Monatlich'],['interval','In Abständen']].filter(([k])=>!automaticOnly||k!=='manual').map(([k,t])=><option key={k} value={k}>{tr(t)}</option>)}</select></label>
 {c&&['once','daily','weekly','monthly'].includes(c.kind)&&<label>{tr('Uhrzeit')}<input type="time" required value={c.time} onChange={e=>patch({time:e.target.value})}/></label>}
 {c?.kind==='once'&&<label>{tr('Datum')}<input type="date" required value={c.date} onChange={e=>patch({date:e.target.value})}/></label>}
 {c?.kind==='weekly'&&<fieldset className="lc-weekdays"><legend>{tr('Wochentage')}</legend>{['Mo','Di','Mi','Do','Fr','Sa','So'].map((t,i)=><label className="lc-check" key={t}><input type="checkbox" checked={c.days.includes(i)} onChange={e=>patch({days:e.target.checked?[...c.days,i]:c.days.filter(d=>d!==i)})}/>{tr(t)}</label>)}</fieldset>}
 {c?.kind==='monthly'&&<label>{tr('Tag im Monat')}<input type="number" min={1} max={31} value={c.month_day} onChange={e=>patch({month_day:Number(e.target.value)})}/></label>}
 {c?.kind==='interval'&&<label>{tr('Abstand in Minuten')}<input type="number" min={1} max={525600} value={c.minutes} onChange={e=>patch({minutes:Number(e.target.value)})}/></label>}
 <label>{tr('Zeitzone')}<input maxLength={80} required value={flow.timezone} onChange={e=>change({...flow,timezone:e.target.value})}/></label><p className="muted">{tr('Sommer- und Winterzeit werden berücksichtigt. Nicht vorhandene Uhrzeiten und fehlende Monatstage werden übersprungen; doppelte Uhrzeiten nur einmal ausgeführt.')}</p></fieldset>
 <aside className="lc-app-preview"><h2>{tr('Nächste Starts · Vorschau')}</h2><p>{clockLabel(flow)}</p>{error&&<p role="alert" className="error">{error}</p>}<div role="status">{loading?tr('Vorschau wird geladen …'):dates.length?<ol>{dates.map(d=><li key={d}>{dateLabel(d,flow.timezone)}</li>)}</ol>:tr(c?.kind==='manual'?'Manuell starten':'Keine zukünftigen Starts.')}</div><p className="muted">{tr('Gilt nach Speichern und Aktivierung.')}</p></aside></div>;
}
