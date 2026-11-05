import {locale,tr} from './i18n';

export type WatchTiming={enabled:boolean;next_review_at?:string|null;effective_review_at?:string|null;timezone:string;quiet_start:number;quiet_end:number};

export function WatchStatus({value,compact=false}:{value:WatchTiming;compact?:boolean}){
 const review=value.effective_review_at||value.next_review_at;
 const hour=(n:number)=>String(n).padStart(2,'0')+':00';
 return <div className="watch-status" role="status">
  {!compact&&<strong>{tr(value.enabled?'Lumen bleibt dran':'Mitdenken ist pausiert')}</strong>}
  <p>{!value.enabled?tr('Keine automatische Prüfung geplant.'):review?<>{tr('Nächste Prüfung')}: <time dateTime={review}>{new Date(review).toLocaleString(locale(),{timeZone:value.timezone,dateStyle:'medium',timeStyle:'short'})}</time> · {value.timezone}</>:tr('Lumen prüft relevante Änderungen. Noch kein fester Folgetermin.')}</p>
  {value.enabled&&<small className="muted">{value.quiet_start===value.quiet_end?tr('Keine Ruhezeit'):tr('Ruhezeit')+': '+hour(value.quiet_start)+'–'+hour(value.quiet_end)+' · '+value.timezone}{review&&value.next_review_at&&review!==value.next_review_at?' · '+tr('Prüfung nach der Ruhezeit'):''}</small>}
 </div>
}
