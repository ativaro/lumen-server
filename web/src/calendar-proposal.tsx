import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type EventPreview={title:string;start:string;end:string;description:string;location:string;repeat?:string;attendees?:string[]};
export type CalendarProposal={id:string;account_id:string|null;native_calendar_id:string|null;before:EventPreview|null;after:EventPreview;state:string;expires:string;detail:string};
export const calendarProposalStates:Record<string,string>={pending:"Freigabe erforderlich",sending:"Wird gespeichert",accepted:"Im Kalender gespeichert",conflict:"Termin inzwischen geändert – neu laden",uncertain:"Speicherung unklar – im Kalender prüfen",declined:"Abgelehnt"};
export function CalendarProposalReview({value,canCreate,run,updated}:{value:CalendarProposal;canCreate:boolean;run:(fn:()=>Promise<void>)=>Promise<void>;updated:()=>Promise<void>}){
  function preview(event:EventPreview){const display=(v:string)=>v.length===10?new Date(v+"T12:00").toLocaleDateString():new Date(v).toLocaleString();return <><h3>{event.title}</h3><p>{display(event.start)} – {display(event.end)}</p><p>{event.location}</p><div className="inbox-body">{event.description}</div>{event.repeat&&event.repeat!=="none"&&<p>{tr(event.repeat==="weekly"?"Wöchentlich":"Monatlich")}</p>}{!!event.attendees?.length&&<p>{tr("Teilnehmende (ohne Einladungsversand)")}: {event.attendees.join(", ")}</p>}</>;}
  return <section className="li-editor"><p className="li-eyebrow">{tr(calendarProposalStates[value.state]||value.state)}</p>{value.before&&<><h2>{tr("Bisher")}</h2>{preview(value.before)}<hr/></>}<h2>{tr("Vorgeschlagen")}</h2>{preview(value.after)}
    {value.detail&&<p className="li-notice">{tr(value.detail)}</p>}
    {value.state==="pending"&&<div className="li-notice"><p><ShieldCheck size={18}/> {tr("Nur diese geprüfte Terminänderung wird gespeichert.")}</p>
      {Date.parse(value.expires)<=Date.now()?<p>{tr("Dieser Vorschlag ist abgelaufen. Einen neuen Vorschlag anlegen.")}</p>:<div className="inline-actions">{["decline","approve"].map(action=><button key={action} className={action==="approve"?"primary":""} disabled={!canCreate} onClick={()=>void run(async()=>{await api("/calendar/proposals/"+value.id+"/"+action,{});await updated();})}>{tr(action==="approve"?"Im Kalender speichern":"Ablehnen")}</button>)}</div>}
    </div>}
  </section>;
}
