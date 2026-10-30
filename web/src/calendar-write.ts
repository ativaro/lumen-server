import type {Appointment} from './calendar';
export type Recurrence={interval:number;weekdays:number[];count:number|null;until:string|null};
export const emptyRecurrence=():Recurrence=>({interval:1,weekdays:[],count:null,until:null});
export const calendarEventBody=(event:Appointment)=>({id:event.id,revision:Math.max(1,event.revision),title:event.title,start:event.start,end:event.end,description:event.description,location:event.location,source_id:event.source_id||null,repeat:event.repeat||'none',timezone:event.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:event.reminder_minutes||0,attendees:(event.attendees||[]).filter(Boolean),recurrence:event.recurrence||emptyRecurrence(),local_time:true});
