import {useEffect,useState} from 'react';
import {Check,Palette,Plus,X} from 'lucide-react';
import {tr} from './i18n';
export type EventStyle={color:string|null;labels:string[]};
export const colorNames={mint:'Mint',blue:'Blau',amber:'Bernstein',violet:'Violett',rose:'Rose'};
export function CalendarEventStyle({value,busy,change}:{value:EventStyle;busy:boolean;change:(value:EventStyle)=>void}){
 const [label,setLabel]=useState('');
 useEffect(()=>{if(value.labels.some(v=>v.toLocaleLowerCase()===label.trim().toLocaleLowerCase()))setLabel('');},[value.labels,label]);
 function add(){const next=label.trim();if(!next||value.labels.some(v=>v.toLocaleLowerCase()===next.toLocaleLowerCase()))return;change({...value,labels:[...value.labels,next]});}
 return <section className="li-event-style li-event-section">
  <h3><Palette size={17}/>{tr('Farbe & Labels')}</h3>
  <div className="li-event-colors" role="group" aria-label={tr('Terminfarbe')}>
   {Object.entries({default:'Kalender',...colorNames}).map(([id,title])=><button type="button" key={id} disabled={busy} aria-label={tr('Terminfarbe')+': '+tr(title)} aria-pressed={(value.color||'default')===id} onClick={()=>change({...value,color:id==='default'?null:id})}><span className="li-color-swatch" style={{background:id==='default'?'var(--accent)':`var(--calendar-${id})`}}>{(value.color||'default')===id&&<Check size={12}/>}</span>{tr(title)}</button>)}
  </div>
  <div className="li-event-labels">{value.labels.map(item=><button type="button" key={item} disabled={busy} aria-label={tr('Label entfernen')+': '+item} onClick={()=>change({...value,labels:value.labels.filter(v=>v!==item)})}>{item}<X size={13}/></button>)}</div>
  <div className="li-label-entry"><input aria-label={tr('Neues Label')} placeholder={tr('Label hinzufügen')} maxLength={50} disabled={busy||value.labels.length>=10} value={label} onChange={e=>setLabel(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();add();}}}/><button type="button" aria-label={tr('Label hinzufügen')} disabled={busy||!label.trim()||value.labels.length>=10} onClick={add}><Plus size={17}/></button></div>
  <p className="muted">{tr('Nur für dich · gilt für die ganze Terminserie.')}</p>
 </section>;
}
