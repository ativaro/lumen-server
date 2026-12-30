import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import {calendarDateTime,calendarInput,shiftCalendarDay} from "./calendar-month";

/** A change of an appointment in a connected calendar that waits for her review; Lumen's own calendar has none. */
type EventPreview={title:string;start:string;end:string;description:string;location:string};
export type CalendarProposal={compare_ref?:{calendar_id:string;event_id:string};id:string;source_id?:string|null;account_id:string|null;before:EventPreview|null;after:EventPreview;state:string;expires:string;detail:string};
export const meetingMoves = () => tr("Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.");
/** Whether saving would move the appointment to another time to come, which a meeting follows. */
export function movesMeeting(previous:string,{start,timezone}:{start:string;timezone?:string}){
  try{return start!==calendarInput(previous,timezone)&&start>calendarInput(new Date().toISOString(),timezone);}
  catch(error){
    // The free-text zone may still be incomplete. Keep the draft and wait to show the hint.
    if(error instanceof RangeError)return false;
    throw error;
  }
}
const states:Record<string,string>={pending:"Wartet auf deine Erlaubnis",sending:"Wird gespeichert",accepted:"Im Kalender gespeichert",conflict:"Nicht gespeichert, nichts geändert – neu laden",uncertain:"Speicherung unklar – im Kalender prüfen",declined:"Abgelehnt"};
export const canDecideProposal=(value:CalendarProposal)=>value.state==="pending"&&Date.parse(value.expires)>Date.now();
/** Where a proposal stands, in words. */
export const calendarProposalState=(value:CalendarProposal)=>
  value.state==="pending"&&!canDecideProposal(value)?"Abgelaufen":states[value.state]||value.state;
export function CalendarProposalReview({value,canCreate,run,updated}:{value:CalendarProposal;canCreate:boolean;run:(fn:()=>Promise<void>)=>Promise<void>;updated:()=>Promise<void>}){
  function preview(event:EventPreview){return <><h3>{event.title}</h3><p>{calendarDateTime(event.start)} – {calendarDateTime(event.end.length===10?shiftCalendarDay(event.end,-1):event.end)}</p><p>{event.location}</p><div className="inbox-body">{event.description}</div></>;}
  return <section className="li-editor"><p className="li-eyebrow">{tr(calendarProposalState(value))}</p>
    {value.before&&<><h2>{tr("Bisher")}</h2>{preview(value.before)}<hr/></>}<h2>{tr("Vorgeschlagen")}</h2>{preview(value.after)}
    {value.source_id&&<p><a href={"/?app=inbox&mail="+value.source_id}>{tr("Originalmail öffnen")}</a></p>}{value.detail&&<p className="li-notice">{tr(value.detail)}</p>}
    {value.state==="pending"&&<div className="li-notice"><p><ShieldCheck size={18}/> {tr("Nur diese geprüfte Terminänderung wird gespeichert.")}</p>
      {!canDecideProposal(value)?<p>{tr("Dieser Vorschlag ist abgelaufen. Einen neuen Vorschlag anlegen.")}</p>:<div className="inline-actions">{["decline","approve"].map(action=><button key={action} className={action==="approve"?"primary":""} disabled={!canCreate} onClick={()=>void run(async()=>{await api("/calendar/proposals/"+value.id+"/"+action,{});await updated();})}>{tr(action!=="approve"?"Ablehnen":"Im Kalender speichern")}</button>)}</div>}
    </div>}
  </section>;
}
