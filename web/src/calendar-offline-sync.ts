import type {Appointment} from './calendar';
import type {CalendarInfo} from './calendar-sharing';
import type {OfflineManifest} from './inbox-offline-store';
import {calendarEventBody} from './calendar-write.ts';
export type OfflineCalendar={calendars:CalendarInfo[];events:Appointment[];start:string;end:string;zone:string;cached:number};
export type OfflineCalendarDraft={id:string;calendar:CalendarInfo;event:Appointment;original:Appointment|null;updated:number;submitted:boolean;proposal?:string};
type Request=<T>(path:string,body?:unknown,method?:string)=>Promise<T>;
export async function syncOfflineCalendar(manifest:OfflineManifest,draft:OfflineCalendarDraft,request:Request,authenticate:(csrf:string,owner:string)=>void){
 let path:string,payload:unknown;
 try{
 const profile=await request<{user:{id:string;csrf:string}}>('/me');
 if(profile.user.id!==manifest.user)throw Error('Mit dem Konto dieser Offlinekopie anmelden. Der lokale Entwurf bleibt erhalten.');
 authenticate(profile.user.csrf,profile.user.id);
 const calendars=await request<CalendarInfo[]>('/calendar/overview'),calendar=calendars.find(row=>row.id===draft.calendar.id&&!row.archived&&['owner','editor'].includes(row.role));
 if(!calendar||calendar.source!==draft.calendar.source||calendar.account_id!==draft.calendar.account_id)throw Error('Kalenderzugriff oder Quelle geändert. Der lokale Entwurf bleibt erhalten.');
 if(draft.event.calendar_id!==calendar.id||draft.original&&draft.original.calendar_id!==calendar.id)throw Error('Der Entwurf gehört nicht zu diesem Kalender.');
 if(draft.original){
  if(draft.original.repeat&&draft.original.repeat!=='none')throw Error('Serien online mit ausdrücklichem Änderungsumfang bearbeiten.');
  const current=await request<Appointment>('/calendar/view/'+calendar.id+'/events/'+draft.original.id);
  if(current.revision!==draft.original.revision||current.external?.etag!==draft.original.external?.etag)throw Error('Der Servertermin wurde inzwischen geändert. Beide Fassungen bleiben erhalten.');
 }
 const body=calendarEventBody(draft.event);
 if(calendar.source&&calendar.source!=='native'){
  if(draft.original?.external?.readonly||draft.event.repeat&&draft.event.repeat!=='none'||draft.event.attendees?.length||draft.event.reminder_minutes)throw Error('Diesen Anbietertermin in der verbundenen Kalenderansicht prüfen.');
  path='/calendar/view/'+calendar.id+'/proposals';payload={...body,id:draft.id,path:draft.original?.external?.path||'',etag:draft.original?.external?.etag||''};
 }else if(draft.original){path='/calendar/local/'+calendar.id+'/events/'+draft.original.id+'/proposals';payload={request_id:draft.id,event:body};}
 else{path='/calendar/local/'+calendar.id+'/proposals';payload={...body,id:draft.id};}
 }catch(error){throw Object.assign(error as Error,{safeToEdit:true});}
 const result=await request<{id:string;state:string}>(path,payload,'POST');
 if(result.id!==draft.id||!['pending','accepted','conflict','uncertain','declined','sending'].includes(result.state))throw Error('Keine passende Bestätigung erhalten. Denselben Entwurf erneut prüfen.');
 return result;
}
