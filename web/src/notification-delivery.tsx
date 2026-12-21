import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
type Delivery={revision:number;modes:Record<string,string>;timezone:string;quiet_from:number;quiet_until:number;digest_hour:number};
const kinds=[['result','Ergebnisse'],['question','Rückfragen'],['decision','Entscheidungen'],['suggestion','Vorschläge'],['problem','Probleme'],['reminder','Erinnerungen'],['message','Chat und weitere Mitteilungen']];
export function NotificationDelivery(){
  const [value,setValue]=useState<Delivery|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState(false);
  async function load(){try{const row=await api<Delivery>('/notifications/delivery');if(row.revision===0)row.timezone=Intl.DateTimeFormat().resolvedOptions().timeZone;setValue(row);}catch(e){setError((e as Error).message);}}
  useEffect(()=>{void load();const again=()=>void load();window.addEventListener('lumen-delivery',again);return()=>window.removeEventListener('lumen-delivery',again);},[]);
  async function save(){if(!value||busy)return;setBusy(true);setError('');setSaved(false);try{setValue(await api<Delivery>('/notifications/delivery',value,'PUT'));setSaved(true);}catch(e){await load();setError((e as Error).message);}finally{setBusy(false);}}
  return <details className="notification-delivery"><summary>{tr('Zustellung und Ruhezeit')}</summary><p>{tr('Alle Meldungen bleiben in Lumen Notification. Zusätzliche Push-Hinweise sind freiwillig; iPhone und Desktop beachten außerdem ihre eigenen Mitteilungseinstellungen.')}</p>
    {value&&<fieldset disabled={busy}><legend>{tr('Zusätzlich aufs Handy')}</legend>
      {kinds.map(([key,label])=><label key={key}>{tr(label)}<select value={value.modes[key]??(key==='message'?'':'inbox')} onChange={e=>{setSaved(false);const modes={...value.modes,[key]:e.target.value};if(!e.target.value)delete modes[key];setValue({...value,modes});}}>
        {key==='message'&&<option value="">{tr('Standard')}</option>}<option value="inbox">{tr('Nur in Lumen')}</option><option value="immediate">{tr('Zeitnah')}</option><option value="digest">{tr('Tägliche Zusammenfassung')}</option></select></label>)}
      <p>{tr('Standard: Chat-Nachrichten direkt an dich und mit @ kommen zeitnah, alles andere bleibt in Lumen.')}</p>
      <p>{tr('Bereits erlaubte proaktive Hinweise bleiben erhalten, bis du hier eine Zustellung für Vorschläge festlegst.')}</p>
      <label>{tr('Zeitzone')}<input value={value.timezone} onChange={e=>setValue({...value,timezone:e.target.value})}/></label>
      {([['quiet_from','Ruhe ab'],['quiet_until','Ruhe bis'],['digest_hour','Zusammenfassung um']] as const).map(([key,label])=><label key={key}>{tr(label)}<select value={value[key]} onChange={e=>setValue({...value,[key]:Number(e.target.value)})}>{Array.from({length:24},(_,i)=><option key={i} value={i}>{String(i).padStart(2,'0')}:00</option>)}</select></label>)}
      <p className="muted">{tr('In dieser einen Ruhezeit warten Meldungen und Inbox-Hinweise, und Lumen startet von sich aus nichts; geplante Routinen laufen trotzdem. Gleiche Uhrzeiten schalten sie aus. Eine Zusammenfassung während der Ruhezeit wartet bis zu deren Ende.')}</p>
      <button className="primary" onClick={()=>void save()}>{tr('Zustellung speichern')}</button>
    </fieldset>}
    {error&&<p className="error" role="alert">{error}</p>}{saved&&<p role="status">{tr('Zustellung gespeichert.')}</p>}
  </details>;
}
