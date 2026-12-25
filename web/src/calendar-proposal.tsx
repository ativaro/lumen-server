import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import {calendarDateTime,shiftCalendarDay} from "./calendar-month";

type EventPreview={title:string;start:string;end:string;description:string;location:string;repeat?:string;attendees?:string[];timezone?:string;reminder_minutes?:number;recurrence?:{interval:number;weekdays:number[];count?:number|null;until?:string|null}};
export type CalendarProposal={compare_ref?:{calendar_id:string;event_id:string};id:string;source_id?:string|null;account_id:string|null;native_calendar_id:string|null;before:EventPreview|null;after:EventPreview;state:string;expires:string;detail:string};
export const calendarProposalStates:Record<string,string>={pending:"Wartet auf deine Erlaubnis",sending:"Wird gespeichert",accepted:"Im Kalender gespeichert",conflict:"Termin oder Zugriff geändert – neu laden",uncertain:"Speicherung unklar – im Kalender prüfen",declined:"Abgelehnt"};
export function CalendarProposalReview({value,canCreate,run,updated}:{value:CalendarProposal;canCreate:boolean;run:(fn:()=>Promise<void>)=>Promise<void>;updated:()=>Promise<void>}){
  function preview(event:EventPreview){const display=calendarDateTime;return <><h3>{event.title}</h3><p>{display(event.start)} – {display(event.end.length===10?shiftCalendarDay(event.end,-1):event.end)}</p><p>{event.location}</p><div className="inbox-body">{event.description}</div>{event.repeat&&event.repeat!=="none"&&<p>{tr(({daily:"Täglich",weekly:"Wöchentlich",monthly:"Monatlich",yearly:"Jährlich"} as Record<string,string>)[event.repeat]||event.repeat)}</p>}{event.timezone&&<p>{tr("Zeitzone")}: {event.timezone}</p>}{event.repeat&&event.repeat!=='none'&&event.recurrence&&<p>{tr("Intervall")}: {event.recurrence.interval}{!!event.recurrence.weekdays?.length&&<> · {tr("Wochentage")}: {event.recurrence.weekdays.map(day=>tr(['Mo','Di','Mi','Do','Fr','Sa','So'][day])).join(', ')}</>}{event.recurrence.count&&<> · {tr("Anzahl")}: {event.recurrence.count}</>}{event.recurrence.until&&<> · {tr("Bis")}: {display(event.recurrence.until)}</>}</p>}{!!event.reminder_minutes&&<p>{tr("Erinnerung")}: {event.reminder_minutes} {tr("Minuten vorher")}</p>}{!!event.attendees?.length&&<p>{tr("Teilnehmende (ohne Einladungsversand)")}: {event.attendees.join(", ")}</p>}</>;}
  return <section className="li-editor"><p className="li-eyebrow">{tr(calendarProposalStates[value.state]||value.state)}</p>{value.before&&<><h2>{tr("Bisher")}</h2>{preview(value.before)}<hr/></>}<h2>{tr("Vorgeschlagen")}</h2>{preview(value.after)}
    {value.source_id&&<p><a href={"/?app=inbox&mail="+value.source_id}>{tr("Originalmail öffnen")}</a></p>}{value.detail&&<p className="li-notice">{tr(value.detail)}</p>}
    {value.state==="pending"&&<div className="li-notice"><p><ShieldCheck size={18}/> {tr("Nur diese geprüfte Terminänderung wird gespeichert.")}</p>
      {Date.parse(value.expires)<=Date.now()?<p>{tr("Dieser Vorschlag ist abgelaufen. Einen neuen Vorschlag anlegen.")}</p>:<div className="inline-actions">{["decline","approve"].map(action=><button key={action} className={action==="approve"?"primary":""} disabled={!canCreate} onClick={()=>void run(async()=>{await api("/calendar/proposals/"+value.id+"/"+action,{});await updated();})}>{tr(action==="approve"?"Im Kalender speichern":"Ablehnen")}</button>)}</div>}
    </div>}
  </section>;
}
