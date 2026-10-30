import {useEffect,useState} from 'react';
import {tr} from './i18n';
export type EventStyle={color:string|null;labels:string[]};
export const colorNames={mint:'Mint',blue:'Blau',amber:'Bernstein',violet:'Violett',rose:'Rose'};
export function CalendarEventStyle({value,busy,change}:{value:EventStyle;busy:boolean;change:(value:EventStyle)=>void}){
 const [label,setLabel]=useState('');
 useEffect(()=>{if(value.labels.some(v=>v.toLocaleLowerCase()===label.trim().toLocaleLowerCase()))setLabel('');},[value.labels,label]);
 function add(){const next=label.trim();if(!next||value.labels.some(v=>v.toLocaleLowerCase()===next.toLocaleLowerCase()))return;change({...value,labels:[...value.labels,next]});}
 return <section className="li-event-style"><h3>{tr('Farbe & Labels')}</h3><p className="muted">{tr('Deine persönliche Darstellung, auch für verbundene Kalender. Die Farbe gilt für alle Vorkommen dieses Termins.')}</p><label>{tr('Terminfarbe')}<select disabled={busy} value={value.color||''} onChange={e=>change({...value,color:e.target.value||null})}><option value="">{tr('Kalenderfarbe')}</option>{Object.entries(colorNames).map(([id,title])=><option key={id} value={id}>{tr(title)}</option>)}</select></label>
 <div className="inline-actions">{value.labels.map(item=><button type="button" key={item} disabled={busy} aria-label={tr('Label entfernen')+': '+item} onClick={()=>change({...value,labels:value.labels.filter(v=>v!==item)})}>{item} ×</button>)}</div>
 <div className="inline-actions"><input aria-label={tr('Neues Label')} placeholder={tr('Zum Beispiel Arbeit oder Familie')} maxLength={50} disabled={busy||value.labels.length>=10} value={label} onChange={e=>setLabel(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();add();}}}/><button type="button" disabled={busy||!label.trim()||value.labels.length>=10} onClick={add}>{tr('Label hinzufügen')}</button></div></section>;
}
