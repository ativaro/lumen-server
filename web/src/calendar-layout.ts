export const calendarDay=(d:Date)=>[d.getFullYear(),String(d.getMonth()+1).padStart(2,"0"),String(d.getDate()).padStart(2,"0")].join("-");
export const shiftCalendarDay=(text:string,amount:number)=>{const date=new Date(text+"T12:00");date.setDate(date.getDate()+amount);return calendarDay(date);};
export function calendarAllDay(start:string,end:string,allDay:boolean){
  if(!allDay)return {start:start+'T09:00',end:end+'T09:30'};
  const first=start.slice(0,10),last=end.slice(0,10);
  return {start:first,end:last>first&&/^T00:00(?::00(?:\.0+)?)?$/.test(end.slice(10))?shiftCalendarDay(last,-1):last};
}
/** The end that keeps an appointment's length when its start moves; `kept` holds that length while the start is half typed. */
export function movedEnd(start:string,end:string,next:string,kept:{current:number}){
  const at=(text:string)=>+new Date(text.length===10?text+"T00:00Z":text+"Z"),length=at(end)-at(start);
  if(length>=0)kept.current=length;
  return next&&!(length<0)?new Date(at(next)+kept.current).toISOString().slice(0,next.length):end;
}
export const calendarInput=(text:string,zone?:string)=>{
  if(!text||text.length===10)return text;
  if(!zone)return new Date(new Date(text).getTime()-new Date(text).getTimezoneOffset()*60000).toISOString().slice(0,16);
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(text));
  const value=(key:string)=>parts.find(part=>part.type===key)!.value;
  return value('year')+'-'+value('month')+'-'+value('day')+'T'+value('hour')+':'+value('minute');
};
export type CalendarEntry={title:string;start:string;end:string;color?:string;labels?:string[]};
export const calendarOverlaps=(event:CalendarEntry,key:string,end=shiftCalendarDay(key,1))=>event.start.length===10?event.start<end&&event.end>key:new Date(event.start)<new Date(end+"T00:00")&&new Date(event.end)>new Date(key+"T00:00");

export function calendarWeekStart(key:string,weekStart:"monday"|"sunday"){
  const weekday=new Date(key+"T12:00").getDay();return shiftCalendarDay(key,-(weekStart==="monday"?(weekday+6)%7:weekday));
}
export function calendarIdentity(event:CalendarEntry&{id?:string;calendar_id?:string}){
  return [event.calendar_id||"",event.id||event.title,event.start].join("|");
}
export type TimedEntry<T>={event:T;start:number;end:number;lane:number;lanes:number;group:number};
export function calendarLanes<T extends CalendarEntry>(events:T[],key:string):TimedEntry<T>[] {
  const minutes=(text:string)=>{const date=new Date(text);return date.getHours()*60+date.getMinutes()+date.getSeconds()/60;};
  const rows=events.filter(e=>e.start.length>10&&calendarOverlaps(e,key)).map(event=>({event,
    start:calendarDay(new Date(event.start))<key?0:minutes(event.start),
    end:calendarDay(new Date(event.end))>key?1440:minutes(event.end),lane:0,lanes:1,group:0})).sort((a,b)=>a.start-b.start||b.end-a.end||calendarIdentity(a.event).localeCompare(calendarIdentity(b.event)));
  for(const row of rows)if(row.end<=row.start)row.end=Math.min(1440,row.start+(+new Date(row.event.end)-+new Date(row.event.start))/60000);
  let cluster:TimedEntry<T>[]=[],ends:number[]=[],until=-1,group=0;
  const finish=()=>{for(const row of cluster)row.lanes=ends.length;cluster=[];ends=[];group++;};
  for(const row of rows){if(row.start>=until){finish();until=-1;}let lane=ends.findIndex(end=>end<=row.start);if(lane<0)lane=ends.length;ends[lane]=row.end;row.lane=lane;row.group=group;until=Math.max(until,row.end);cluster.push(row);}
  finish();return rows;
}
