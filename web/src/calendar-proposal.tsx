import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import {calendarDateTime,shiftCalendarDay} from "./calendar-month";
import type {Appointment} from "./calendar";
import type {CalendarInfo} from "./calendar-sharing";

type EventPreview={title:string;start:string;end:string;description:string;location:string;occurrence_key?:string;cancelled?:boolean;meeting?:unknown;can_move_meeting?:boolean;repeat?:string;attendees?:string[];timezone?:string;reminder_minutes?:number;recurrence?:{interval:number;weekdays:number[];count?:number|null;until?:string|null}};
export type CalendarProposal={compare_ref?:{calendar_id:string;event_id:string};id:string;source_id?:string|null;account_id:string|null;native_calendar_id:string|null;before:EventPreview|null;after:EventPreview;state:string;expires:string;detail:string};
export const meetingMoves = () => tr("Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.");
const states:Record<string,string>={pending:"Wartet auf deine Erlaubnis",sending:"Wird gespeichert",accepted:"Im Kalender gespeichert",conflict:"Termin oder Zugriff geändert – neu laden",uncertain:"Speicherung unklar – im Kalender prüfen",declined:"Abgelehnt"};
/** Which of a series a proposal means: one day of it or all of it. */
export function calendarProposalScope(value:CalendarProposal){
  const start=value.before?.start;
  // The day this time stands on in her calendar; its key in a series is the time it was first planned for, in UTC.
  if(value.after.occurrence_key&&start)return tr("Nur am")+" "+new Date(start.length===10?start+"T12:00":start).toLocaleDateString(locale(),{weekday:"short",day:"numeric",month:"long"});
  return value.before?.repeat&&value.before.repeat!=="none"?tr("Die gesamte Serie"):"";
}
/** Where a proposal stands, in words: what she cancelled is not "saved", it lies in the bin. */
export const calendarProposalState=(value:CalendarProposal)=>value.after.cancelled&&value.state==="accepted"?"Im Papierkorb":states[value.state]||value.state;
/** What allowing answers; `event` is the series as it stands afterwards, when one time of it was changed. */
export type CalendarProposalDone={event?:Appointment};
export function CalendarProposalReview({value,calendar,canCreate,run,updated}:{value:CalendarProposal;calendar?:CalendarInfo;canCreate:boolean;run:(fn:()=>Promise<void>)=>Promise<void>;updated:(done:CalendarProposalDone)=>Promise<void>}){
  const cancel=!!value.after.cancelled,one=!!value.after.occurrence_key,scope=calendarProposalScope(value);
  const moves = value.before?.can_move_meeting && !cancel && !one && value.after.repeat === "none"
    && value.after.start.length > 10 && Date.parse(value.after.start) > Date.now()
    && Date.parse(value.after.start) !== Date.parse(value.before.start);
  function preview(source:EventPreview){const display=calendarDateTime,event=one?{...source,repeat:"none"}:source;return <><h3>{event.title}</h3><p>{display(event.start)} – {display(event.end.length===10?shiftCalendarDay(event.end,-1):event.end)}</p><p>{event.location}</p><div className="inbox-body">{event.description}</div>{event.repeat&&event.repeat!=="none"&&<p>{tr(({daily:"Täglich",weekly:"Wöchentlich",monthly:"Monatlich",yearly:"Jährlich"} as Record<string,string>)[event.repeat]||event.repeat)}</p>}{event.timezone&&<p>{tr("Zeitzone")}: {event.timezone}</p>}{event.repeat&&event.repeat!=='none'&&event.recurrence&&<p>{tr("Intervall")}: {event.recurrence.interval}{!!event.recurrence.weekdays?.length&&<> · {tr("Wochentage")}: {event.recurrence.weekdays.map(day=>tr(['Mo','Di','Mi','Do','Fr','Sa','So'][day])).join(', ')}</>}{event.recurrence.count&&<> · {tr("Anzahl")}: {event.recurrence.count}</>}{event.recurrence.until&&<> · {tr("Bis")}: {display(event.recurrence.until)}</>}</p>}{!!event.reminder_minutes&&<p>{tr("Erinnerung")}: {event.reminder_minutes} {tr("Minuten vorher")}</p>}{!!event.attendees?.length&&<p>{tr("Teilnehmende (ohne Einladungsversand)")}: {event.attendees.join(", ")}</p>}</>;}
  return <section className="li-editor"><p className="li-eyebrow">{tr(calendarProposalState(value))}</p>{scope&&<p><strong>{scope}</strong></p>}{calendar&&<p>{tr("Kalender")}: {calendar.title}</p>}
    {cancel&&value.before?<><h2>{tr("Termin fällt weg")}</h2>{preview(value.before)}{value.state==="pending"&&<p>{tr("Er kommt in den Papierkorb des Kalenders. Dort kannst du ihn wiederherstellen.")} {tr("Dabei wird niemand benachrichtigt.")}{calendar?.shared&&<> <strong>{tr("Der Termin fällt auch für die anderen weg, mit denen der Kalender geteilt ist.")}</strong></>}</p>}</>:<>{value.before&&<><h2>{tr("Bisher")}</h2>{preview(value.before)}<hr/></>}<h2>{tr("Vorgeschlagen")}</h2>{preview(value.after)}</>}
    {!!value.before?.meeting&&<p>{tr("Dieser Termin gehört zu einer Besprechung im Chat.")} {moves ? meetingMoves() : tr("Die Besprechung selbst bleibt bestehen.")}</p>}
    {value.source_id&&<p><a href={"/?app=inbox&mail="+value.source_id}>{tr("Originalmail öffnen")}</a></p>}{value.detail&&<p className="li-notice">{tr(value.detail)}</p>}
    {value.state==="pending"&&<div className="li-notice"><p><ShieldCheck size={18}/> {tr("Nur diese geprüfte Terminänderung wird gespeichert.")}</p>
      {Date.parse(value.expires)<=Date.now()?<p>{tr("Dieser Vorschlag ist abgelaufen. Einen neuen Vorschlag anlegen.")}</p>:<div className="inline-actions">{["decline","approve"].map(action=><button key={action} className={action==="approve"?"primary":""} disabled={!canCreate} onClick={()=>void run(async()=>{await updated(await api<CalendarProposalDone>("/calendar/proposals/"+value.id+"/"+action,{}));})}>{tr(action!=="approve"?"Ablehnen":cancel?"Absage erlauben":"Im Kalender speichern")}</button>)}</div>}
    </div>}
  </section>;
}
