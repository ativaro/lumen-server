import {locale,tr} from './i18n';

export type WatchTiming={enabled:boolean;next_review_at?:string|null;effective_review_at?:string|null;timezone:string;quiet_start:number;quiet_end:number;budget?:{limit:number;remaining:number;priority_remaining?:number;resumes_at:string|null}|null};

export function WatchStatus({value,compact=false}:{value:WatchTiming;compact?:boolean}){
 const review=value.effective_review_at||value.next_review_at;
 const exhausted=value.enabled&&value.budget?.remaining===0;
 const reserved=exhausted&&review&&(value.budget?.priority_remaining??0)>0;
 const hour=(n:number)=>String(n).padStart(2,'0')+':00';
 return <div className="watch-status" role="status">
  {!compact&&<strong>{tr(reserved?'Nächste Prüfung':exhausted?'Wartet auf Tagesbudget':value.enabled?'Lumen bleibt dran':'Mitdenken ist pausiert')}</strong>}
  <p>{!value.enabled?tr('Keine automatische Prüfung geplant.'):exhausted&&!reserved?<>{tr('Das Tagesbudget für automatische Prüfungen ist erreicht.')} {value.budget?.resumes_at&&<>{tr('Weitere Prüfungen frühestens ab')} <time dateTime={value.budget.resumes_at}>{new Date(value.budget.resumes_at).toLocaleString(locale(),{timeZone:value.timezone,dateStyle:'medium',timeStyle:'short'})}</time> · {value.timezone}</>}</>:review?<>{tr('Nächste Prüfung')}: <time dateTime={review}>{new Date(review).toLocaleString(locale(),{timeZone:value.timezone,dateStyle:'medium',timeStyle:'short'})}</time> · {value.timezone}</>:tr('Lumen prüft relevante Änderungen. Noch kein fester Folgetermin.')}</p>
  {value.enabled&&<small className="muted">{value.quiet_start===value.quiet_end?tr('Keine Ruhezeit'):tr('Ruhezeit')+': '+hour(value.quiet_start)+'–'+hour(value.quiet_end)+' · '+value.timezone}{!exhausted&&review&&value.next_review_at&&review!==value.next_review_at?' · '+tr('Prüfung nach der Ruhezeit'):''}</small>}
  {value.enabled&&value.budget&&<small className="muted">{value.budget.remaining} / {value.budget.limit} {tr('automatische KI-Aufträge verfügbar · letzte 24 Stunden')}</small>}
 </div>
}
