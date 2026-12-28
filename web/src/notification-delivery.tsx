import { setAccountZone } from "./account-zone.ts";
import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {BrowserPush} from './web-push';
type Delivery={revision:number;modes:Record<string,string>;timezone:string;quiet_from:number;quiet_until:number;digest_hour:number};
const kinds=[['result','Ergebnisse'],['question','Rückfragen'],['decision','Entscheidungen'],['suggestion','Vorschläge'],['problem','Probleme'],['reminder','Erinnerungen'],['message','Chat und weitere Mitteilungen']];
export function NotificationDelivery(){
  const [value,setValue]=useState<Delivery|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState(false);
  async function load(){try{const row=await api<Delivery>('/notifications/delivery');setValue(row);}catch(e){setError((e as Error).message);}}
  useEffect(()=>{void load();},[]);
  async function save(){if(!value||busy)return;setBusy(true);setError('');setSaved(false);try{const row=await api<Delivery>('/notifications/delivery',value,'PUT');setAccountZone(row.timezone);setValue(row);setSaved(true);}catch(e){await load();setError((e as Error).message);}finally{setBusy(false);}}
  return <><BrowserPush/><details className="notification-delivery"><summary>{tr('Zustellung und Ruhezeit')}</summary><p>{tr('Alle Mitteilungen bleiben unter „Mitteilungen“. Zusätzliche Push-Mitteilungen sind freiwillig; diese Wahl gilt für iPhone und eingeschaltete Browser. iPhone und Desktop beachten außerdem ihre eigenen Mitteilungseinstellungen.')}</p>
    {value&&<fieldset disabled={busy}><legend>{tr('Zusätzlich auf deine Geräte')}</legend>
      {kinds.map(([key,label])=><label key={key}>{tr(label)}<select value={value.modes[key]??''} onChange={e=>{setSaved(false);const modes={...value.modes,[key]:e.target.value};if(!e.target.value)delete modes[key];setValue({...value,modes});}}>
        <option value="">{tr('Standard')}</option><option value="inbox">{tr('Nur in Lumen')}</option><option value="immediate">{tr('Zeitnah')}</option><option value="digest">{tr('Tägliche Zusammenfassung')}</option></select></label>)}
      <p>{tr('Standard: Zeitnah kommen Chat-Nachrichten direkt an dich und mit @. Ebenso kommt, was aus deinen Fragen vom iPhone oder aus einem Browser mit eingeschalteten Mitteilungen wird: Ergebnisse, Entscheidungen, Probleme und alles, was Lumen dabei selbst meldet, auch Rückfragen und Vorschläge. Alles andere bleibt in Lumen.')}</p>
      <p>{tr('Bereits erlaubte proaktive Mitteilungen bleiben erhalten, bis du hier eine Zustellung für Vorschläge festlegst.')}</p>
      <label>{tr('Zeitzone')}<input value={value.timezone} onChange={e=>setValue({...value,timezone:e.target.value})}/></label>
      {([['quiet_from','Ruhe ab'],['quiet_until','Ruhe bis'],['digest_hour','Zusammenfassung um']] as const).map(([key,label])=><label key={key}>{tr(label)}<select value={value[key]} onChange={e=>setValue({...value,[key]:Number(e.target.value)})}>{Array.from({length:24},(_,i)=><option key={i} value={i}>{String(i).padStart(2,'0')}:00</option>)}</select></label>)}
      <p className="muted">{tr('In dieser einen Ruhezeit warten Mitteilungen, auch die aus der Inbox, und Lumen startet von sich aus nichts; geplante Routinen laufen trotzdem. Gleiche Uhrzeiten schalten sie aus. Eine Zusammenfassung während der Ruhezeit wartet bis zu deren Ende.')}</p>
      <button className="primary" onClick={()=>void save()}>{tr('Zustellung speichern')}</button>
    </fieldset>}
    {error&&<p className="error" role="alert">{error}</p>}{saved&&<p role="status">{tr('Zustellung gespeichert.')}</p>}
  </details></>;
}
