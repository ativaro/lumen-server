import {CalendarCompare,type CalendarComparison} from "./calendar-compare";
import { useEffect, useMemo, useReducer, useRef, useState } from "react";
import { ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, Plus, RefreshCw, Share2, Trash2, MoreHorizontal, Search, ChevronDown, Clock, Users, MapPin } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { InChat } from "./chat-links";
import { CalendarProposalReview,meetingMoves,movesMeeting,canDecideProposal,calendarProposalState,type CalendarProposal } from "./calendar-proposal";
import {CalendarInvitation,CalendarImport,CalendarAttendees} from "./calendar-invitations";
import type {MailDraft} from "./inbox-composer";
import {calendarEventBody as eventBody} from './calendar-write';
import {CalendarOfflineCapture} from './calendar-offline';
import {CalendarCache} from "./calendar-cache";
import {CalendarFind} from "./calendar-find";
import {CalendarTrash} from "./calendar-trash";
import {CalendarReminder} from "./calendar-reminder";
import {calendarAllDay} from "./calendar-layout";
import {CalendarRecurrence,emptyRecurrence,type Recurrence} from "./calendar-recurrence";
import {CalendarEventStyle,colorNames,type EventStyle} from "./calendar-event-style";
import {CalendarWeek} from "./calendar-week";
import {calendarWeekStart,calendarIdentity} from "./calendar-layout";
import type { InboxScope } from "./inbox-chat";
import { CalendarSharing, type CalendarInfo } from "./calendar-sharing";
import "./inbox.css";

export type Appointment = { id: string; calendar_id: string; title: string; start: string; end: string; description: string; location: string; revision: number; source_id?: string | null; meeting?: { chat: string; id: string }; can_move_meeting?: boolean; repeat?: "none" | "daily" | "weekly" | "monthly" | "yearly"; recurrence?:Recurrence; occurrence_key?:string; series_remaining?:number|null; is_exception?:boolean; series_closed?:boolean; series_parent?:string; timezone?: string; reminder_minutes?: number; attendees?: string[]; series_start?: string; series_end?: string;external?:{account_id:string;collection:string;path:string;etag:string;readonly?:boolean}; can_invite?:boolean;responses?:{email:string;status:string}[];invitation?:{uid:string;organizer:string;sequence:number;method:string} };
import { movedEnd } from "./calendar-layout";
import { CalendarMonth,calendarDay as day,shiftCalendarDay as shiftDay,calendarInput as inputTime,calendarOverlaps as overlaps,calendarTime as displayTime,calendarDateTime } from "./calendar-month";
type CalendarPreferences = { view: "month" | "week" | "day" | "agenda"; visible: string[] | null; colors: Record<string,string>;event_styles:Record<string,EventStyle> };
const timeZones=[...new Set(["UTC",Intl.DateTimeFormat().resolvedOptions().timeZone,...(typeof Intl.supportedValuesOf==="function"?Intl.supportedValuesOf("timeZone"):[])])];

const eventDay=(e:Appointment)=>e.start.length===10?e.start:day(new Date(e.start));
const writeable = (c?: CalendarInfo) => c?.role === "owner" || c?.role === "editor";
const localEditable=(c:CalendarInfo)=>(!c.source||c.source==="native")&&writeable(c);

export function CalendarView({ protonAccounts, canCreate, onDirty, onContext, source, initial,onSettings,onCompose,onAccounts,userId,onOffline,onAutomation }: { protonAccounts?:string[]; onAutomation?:()=>void; onOffline?:()=>void;userId?:string;onAccounts?:()=>void;onCompose?:(draft:MailDraft)=>void;onSettings?:()=>void; canCreate: boolean; onDirty: (dirty: boolean) => void; onContext?:(scope:InboxScope)=>void; source?: import("./inbox-mail").InboxMessage; initial?:{calendar:string;event?:string;occurrence?:string} }) {
  type Period={items:Appointment[];start:string;end:string;zone:string;as_of?:string;cached?:boolean;skipped?:number};
  const cache=useMemo(()=>new CalendarCache<Period>(),[userId]),requests=useRef(new Set<AbortController>()),alive=useRef(true),forceSource=useRef(false);
  const [reload,setReload]=useState(0),[sourceStand,setSourceStand]=useState<string[]>([]),[skipped,setSkipped]=useState(0);
  const catalog=useRef<CalendarInfo[]>([]);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;cache.clear();requests.current.forEach(c=>c.abort());requests.current.clear();};},[cache]);
  const [calendars, setCalendars] = useState<CalendarInfo[]>([]), [visible, setVisible] = useState<string[]>([]);
  const [proposals,setProposals]=useState<CalendarProposal[]>([]),[proposal,setProposal]=useState<CalendarProposal|null>(null);
  const pending = proposals.filter(canDecideProposal);
  const nextExpiry = pending.reduce((next, p) => Math.min(next, Date.parse(p.expires)), Infinity);
  const [, redraw] = useReducer((tick: number) => tick + 1, 0);
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return;
    const timer = window.setTimeout(redraw, nextExpiry - Date.now());
    return () => clearTimeout(timer);
  }, [nextExpiry]);
  const [events, setEvents] = useState<Appointment[]>([]);
  const [month, setMonth] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1));
  const [selectedDay, setSelectedDay] = useState(day(new Date()));
  const [view, setView] = useState<"month" | "week" | "day" | "agenda">("month");
  const [pane, setPane] = useState<"event" | "calendar" | "shares" | "proposal" | "trash" | "find" | null>(null);
  const [editing, setEditing] = useState<Appointment | null>(null), [calendar, setCalendar] = useState<CalendarInfo | null>(null);
  const [calendarName, setCalendarName] = useState(""), [allDay, setAllDay] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [comparison,setComparison]=useState<CalendarComparison>();
  const [original,setOriginal]=useState<Appointment|null>(null),[baseline,setBaseline]=useState(""),[undo,setUndo]=useState<{before:Appointment|null;after:Appointment;operation?:string;restore?:boolean}|null>(null);
  const [seriesBase,setSeriesBase]=useState<Appointment|null>(null),[instance,setInstance]=useState<Appointment|null>(null),[editScope,setEditScope]=useState<"one"|"following"|"all">("all");
  const seriesIntent=useRef({operation:crypto.randomUUID(),following:crypto.randomUUID()});
  const [weekStart, setWeekStart] = useState<"monday" | "sunday">("monday");
  const [ready,setReady]=useState(false),[notifyCalendar,setNotifyCalendar]=useState(false),[loadingEvents,setLoadingEvents]=useState(false),[colors,setColors]=useState<Record<string,string>>({});
  const [eventStyles,setEventStyles]=useState<Record<string,EventStyle>>({}),[invitationOpen,setInvitationOpen]=useState(false);
  const inviteAfterSave=useRef(false);
  const [pendingStyle,setPendingStyle]=useState<{id:string;value:EventStyle}|null>(null);
  const generation = useRef(0), initialized = useRef(false), editor = useRef<HTMLDivElement>(null),openedSource=useRef(""),openedInitial=useRef("");
  const clockMinutes=editing?(+new Date(editing.end+"Z")-+new Date(editing.start+"Z"))/60000:0;
  const unchangedTimes=editing&&original&&editing.timezone===original.timezone&&editing.start===inputTime(original.start,editing.timezone)&&editing.end===inputTime(original.end,editing.timezone);
  const durationMinutes=clockMinutes>0?clockMinutes:unchangedTimes?Math.max(0,(+new Date(original.end)-+new Date(original.start))/60000):0;
  const late=!unchangedTimes&&!!editing?.start&&!!editing.end&&(allDay?editing.end<editing.start:!durationMinutes);
  const kept=useRef(0);
  const moveStart=(next:string)=>setEditing({...editing!,start:next,end:movedEnd(editing!.start,editing!.end,next,kept)});
  const dirty = !!(pane === "event" && pendingStyle?.id===editing?.id) || (pane === "event" && writeable(calendar || undefined) && !editing?.external?.readonly && canCreate && JSON.stringify(editing)!==baseline) || (pane === "calendar" && calendarName!==(calendar?.title||""));
  useEffect(()=>onContext?.(editing?.revision?{area:"calendar",resource:editing.id,calendar:editing.calendar_id,occurrence:editing.occurrence_key,title:editing.title}:{area:"calendar"}),[editing?.id,editing?.revision,editing?.occurrence_key,onContext]);
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => { if (pane) editor.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [pane]);
  useEffect(()=>{if(invitationOpen)editor.current?.querySelector(".li-calendar-invitation")?.scrollIntoView({block:"nearest",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});},[invitationOpen]);
  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function refresh() {
    const first = !initialized.current;
    const [rows,changes,prefs]=await Promise.all([api<CalendarInfo[]>("/calendar/overview?include_archived=true"),api<CalendarProposal[]>("/calendar/proposals"),api("/inbox/preferences/calendar")]);
    if(!alive.current)return;
    const changedAccess=catalog.current.some(old=>old.role!=="invited"&&!old.archived&&!rows.some(row=>row.id===old.id&&row.role!=="invited"&&!row.archived));
    if(changedAccess){cache.clear();requests.current.forEach(c=>c.abort());}
    for(const row of rows)if((!row.source||row.source==='native')&&row.stamp&&catalog.current.some(old=>old.id===row.id&&old.stamp===row.stamp&&old.role===row.role))cache.validate(JSON.stringify([row.id,row.revision,row.role,row.stamp])+'|');
    catalog.current=rows;
    setEvents(old=>old.filter(event=>rows.some(row=>row.id===event.calendar_id&&row.role!=="invited"&&!row.archived)));
    setProposals(changes);setProposal(old=>old?changes.find(p=>p.id===old.id)||null:null);
    setCalendars(rows);
    const allowed=rows.filter(c=>c.role!=="invited"&&!c.archived).map(c=>c.id);
    setWeekStart(prefs.week_start);setNotifyCalendar(prefs.notify_calendar);setColors(prefs.colors||{});setEventStyles(prefs.event_styles||{});if(first&&prefs.view)setView(prefs.view);
    setVisible(old=>(first?prefs?.visible??allowed:old).filter((id:string)=>allowed.includes(id)));
    initialized.current=true;setReady(true);
  }
  useEffect(() => { void run(refresh); }, []);
  function presentation(patch:Partial<CalendarPreferences>){if(patch.view)setView(patch.view);void run(async()=>{const saved=await api<CalendarPreferences>("/inbox/preferences/calendar",patch,"PATCH");setColors(saved.colors);setEventStyles(saved.event_styles||{});if(patch.visible!==undefined)setVisible(saved.visible||[]);if(patch.view)setView(patch.view);});}
  function selectDate(key:string){if(!key)return;setSelectedDay(key);setMonth(new Date(key.slice(0,7)+"-01T12:00"));}
  function navigate(amount:number){if(view==="day"||view==="week")selectDate(shiftDay(selectedDay,amount*(view==="week"?7:1)));else selectDate(day(new Date(month.getFullYear(),month.getMonth()+amount,1)));}
  const styled=(event:Appointment)=>({...event,color:"var(--calendar-"+(eventStyles[event.id]?.color||colors[event.calendar_id]||"mint")+")",labels:eventStyles[event.id]?.labels||[]});
  const color=(id:string)=>"var(--calendar-"+(colors[id]||"mint")+")";
  const zone=Intl.DateTimeFormat().resolvedOptions().timeZone;
  const monthRange=(value:Date)=>{const offset=weekStart==='monday'?(value.getDay()+6)%7:value.getDay();return {start:day(new Date(value.getFullYear(),value.getMonth(),-offset)),end:day(new Date(value.getFullYear(),value.getMonth(),44-offset))};};
  const shownRange=view==='day'?{start:selectedDay,end:shiftDay(selectedDay,1)}:view==='week'?{start:calendarWeekStart(selectedDay,weekStart),end:shiftDay(calendarWeekStart(selectedDay,weekStart),7)}:monthRange(month);
  const periodKey=[month.getFullYear(),month.getMonth(),weekStart,zone,...(view==='day'?[selectedDay,'day']:view==='week'?[calendarWeekStart(selectedDay,weekStart),'week']:[])].join('|');
  const selectedKey=JSON.stringify(visible.map(id=>{const row=calendars.find(row=>row.id===id);return [id,row?.revision,row?.role,row?.stamp];}));
  const quietState=useRef({busy,dirty,refresh});quietState.current={busy,dirty,refresh};
  useEffect(()=>{
    const check=()=>{if(document.hidden||quietState.current.busy||quietState.current.dirty)return;void quietState.current.refresh().catch(e=>{if(alive.current)setError(e.message);});};
    const timer=setInterval(check,30000);window.addEventListener('focus',check);return()=>{clearInterval(timer);window.removeEventListener('focus',check);};
  },[cache]);
  useEffect(()=>{
    const token=++generation.current;if(!ready)return;
    const fresh=forceSource.current;forceSource.current=false;
    const range=monthRange,current=shownRange,chosen=visible.map(id=>calendars.find(row=>row.id===id)).filter((row):row is CalendarInfo=>!!row),groups=new Map<string,Period>();
    const prefix=(row:CalendarInfo)=>JSON.stringify([row.id,row.revision,row.role,row.stamp])+'|';
    const key=(row:CalendarInfo,period:typeof current)=>prefix(row)+[period.start,period.end,zone].join('|');
    const covered=(row:CalendarInfo,period:typeof current)=>cache.find(prefix(row),value=>value.zone===zone&&value.start<=period.start&&value.end>=period.end&&(!value.skipped||value.start===period.start&&value.end===period.end));
    const read=async(row:CalendarInfo,period:typeof current,refresh=false):Promise<Period>=>{
      const c=new AbortController();requests.current.add(c);let cursor:string|null=null;const items:Appointment[]=[];let bytes=0,omitted=0;let as_of:string|undefined,cached:boolean|undefined;
      try{do{if(!alive.current)throw new DOMException('Calendar closed','AbortError');const page:{items:Appointment[];next:string|null;as_of?:string;cached?:boolean;skipped?:number}=await api('/calendar/view/'+row.id+'/events?'+new URLSearchParams({start:period.start,end:period.end,timezone:zone,...(refresh?{fresh:'true'}:{}),...(cursor?{after:cursor}:{})}),undefined,undefined,c.signal);bytes+=JSON.stringify(page.items).length*2;if(bytes>8*1024**2||items.length+page.items.length>20000)throw new Error(tr('Zu viele Termine. Eine kleinere Ansicht oder Kalenderauswahl wählen.'));items.push(...page.items);omitted+=page.skipped??0;cursor=page.next;as_of=page.as_of;cached=page.cached;}while(cursor);return {items,as_of,cached,skipped:omitted,...period,zone};}finally{requests.current.delete(c);}
    };
    const publish=()=>{if(token!==generation.current)return;setEvents([...groups.values()].flatMap(value=>value.items).sort((a,b)=>+new Date(a.start)-+new Date(b.start)||a.title.localeCompare(b.title)));setSkipped([...groups.values()].reduce((total,value)=>total+(value.skipped??0),0));setSourceStand([...groups.values()].flatMap(value=>value.as_of?[value.as_of]:[]));};
    for(const row of chosen){const saved=covered(row,current);if(saved)groups.set(row.id,saved);}
    publish();setLoadingEvents(groups.size<chosen.length);
    let prefetch:ReturnType<typeof setTimeout>|undefined;
    void Promise.all(chosen.map(async row=>{try{const value=covered(row,current)||await cache.load(key(row,current),()=>read(row,current,fresh),!!row.source&&row.source!=='native');groups.set(row.id,value);publish();}catch(e){if(token!==generation.current||(e as Error).name==='AbortError')return;groups.delete(row.id);publish();setError(row.title+': '+(e as Error).message);}})).then(()=>{
      if(token!==generation.current)return;setLoadingEvents(false);
      if(chosen.length<=4)prefetch=setTimeout(()=>{if(token!==generation.current)return;for(const amount of [1,-1]){const neighbor=view==='day'?{start:shiftDay(current.start,amount),end:shiftDay(current.end,amount)}:view==='week'?{start:shiftDay(current.start,amount*7),end:shiftDay(current.end,amount*7)}:range(new Date(month.getFullYear(),month.getMonth()+amount,1));for(const row of chosen)if(!covered(row,neighbor))cache.prefetch(key(row,neighbor),()=>read(row,neighbor),!!row.source&&row.source!=='native');}},250);
    });
    return()=>{generation.current++;if(prefetch)clearTimeout(prefetch);};
  },[cache,selectedKey,periodKey,ready,reload]);
  function close(force=false) {if(!force&&dirty&&!confirm(tr("Ungespeicherte Eingaben verwerfen?")))return;setComparison(undefined);setPane(null);setEditing(null);setPendingStyle(null);setConfirmDelete(false);setOriginal(null);setSeriesBase(null);setInstance(null);}
  async function save(event:Appointment,before:Appointment|null){
    const saved=await api<Appointment & {meeting_moved?: boolean}>("/calendar/local/"+event.calendar_id+"/events"+(event.revision?"/"+event.id:""),eventBody(event),event.revision?"PUT":"POST");
    setUndo({before,after:saved});return saved;
  }
  function moveEvent(event:Appointment,key:string,minutes:number){
    const start=new Date(key+"T00:00");start.setMinutes(minutes);
    const moved={...event,start:start.toISOString(),end:new Date(+start+(+new Date(event.end)-+new Date(event.start))).toISOString()};
    void run(async()=>{
      const saved=await save(moved,event);
      refreshEvents();
      setNotice(saved.meeting_moved ? tr("Die Besprechung im Chat wurde für alle verschoben.") : tr("Termin verschoben."));
    });
  }
  function createAt(key:string,minutes=540,duration=30){if(!canCreate||!calendars.some(writeable)||busy)return;selectDate(key);editEvent(undefined,key,minutes,duration);}
  function canEdit(event:Appointment){return !busy&&canCreate&&writeable(calendars.find(c=>c.id===event.calendar_id))&&!event.external&&(!event.repeat||event.repeat==="none");}
  function editEvent(event?:Appointment,key=selectedDay,minutes=540,duration=30){
    setInvitationOpen(false);inviteAfterSave.current=false;setPendingStyle(null);
    if(event?.series_start&&event.repeat!=="none"){
      void run(async()=>{const base=await api<Appointment>("/calendar/view/"+event.calendar_id+"/events/"+event.id);if(base.revision!==event.revision){refreshEvents();setNotice(tr("Diese Serie wurde inzwischen geändert. Bitte den Termin erneut öffnen."));return;}setSeriesBase(base);setInstance(event);setEditScope("one");showEvent(event);});
    }else{setSeriesBase(null);setInstance(null);setEditScope("all");showEvent(event,key,minutes,duration);}
  }
  function scope(next:"one"|"following"|"all"){
    if(!seriesBase||!instance||dirty&&!confirm(tr("Eigene Eingaben vor dem Wechsel des Serienumfangs verwerfen?")))return;
    const event=next==="all"?seriesBase:{...instance,repeat:seriesBase.repeat,recurrence:{...(seriesBase.recurrence||emptyRecurrence()),count:next==="following"?instance.series_remaining??null:seriesBase.recurrence?.count??null}};
    setEditScope(next);showEvent(event);
  }
  async function saveSeries(action:"save"|"cancel"|"reset",event?:Appointment){
    if(!seriesBase||!instance)throw new Error(tr("Serie nicht mehr verfügbar."));
    const body={operation_id:seriesIntent.current.operation,revision:seriesBase.revision,scope:editScope,occurrence:instance.occurrence_key||instance.start,action,
      event:action==="save"&&event?eventBody({...event,id:editScope==="following"?seriesIntent.current.following:seriesBase.id,repeat:editScope==="one"?"none":event.repeat,recurrence:editScope==="one"?emptyRecurrence():event.recurrence}):null};
    const result=await api<{event:Appointment;following:Appointment|null}>("/calendar/local/"+seriesBase.calendar_id+"/events/"+seriesBase.id+"/occurrence",body,"PATCH");
    setUndo({before:null,after:result.event,operation:seriesIntent.current.operation});
  }
  function showEvent(event?: Appointment,key=selectedDay,minutes=540,duration=30) {
    setNotice("");setError("");
    const target = event ? calendars.find(c => c.id === event.calendar_id) : calendars.find(c=>!c.archived&&writeable(c));
    if (!target) { setNotice(tr("Lege zuerst einen Kalender an oder lass dir Bearbeitungsrechte geben.")); return; }
    setCalendar(target); setAllDay(event?.start.length === 10); setConfirmDelete(false);
    const beginning=event?.start,ending=event?.end;
    seriesIntent.current={operation:crypto.randomUUID(),following:crypto.randomUUID()};
    const slot=new Date(key+"T00:00");slot.setMinutes(minutes);
    const draft:Appointment=event ? { ...event, start: inputTime(beginning!,event?.timezone), end: ending!.length===10 ? shiftDay(ending!,-1) : inputTime(ending!,event?.timezone) } : {
      id: crypto.randomUUID(), calendar_id: target.id, title: "", start: inputTime(slot.toISOString()), end: inputTime(new Date(+slot+duration*60000).toISOString()), description: "", location: "", revision: 0, repeat:"none",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:0,attendees:[],
    };setOriginal(event?{...event,start:beginning!,end:ending!}:null);setEditing(draft);setBaseline(JSON.stringify(draft));setPane("event");
  }
  useEffect(() => {
    if (!source || !calendars.length || openedSource.current===source.reference_id) return;
    const target=calendars.find(c=>!c.archived&&writeable(c));
    if (!target) {setNotice(tr("Lege zuerst einen Kalender an oder lass dir Bearbeitungsrechte geben."));return;}
    openedSource.current=source.reference_id;setBaseline("");setOriginal(null);setCalendar(target);setAllDay(false);setEditing({id:crypto.randomUUID(),calendar_id:target.id,title:source.subject.slice(0,200),start:selectedDay+"T09:00",end:selectedDay+"T09:30",description:(source.body||"").slice(0,12000),location:"",revision:0,source_id:source.reference_id,repeat:"none",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:0,attendees:[]});setPane("event");
  }, [source?.reference_id, calendars.length]);
  useEffect(()=>{
    const key=initial?[initial.calendar,initial.event||'',initial.occurrence||''].join(':'):'';
    if(!initial||!ready||openedInitial.current===key)return;
    if(!calendars.some(row=>row.id===initial.calendar&&!row.archived&&row.role!=='invited')){openedInitial.current=key;setError(tr('Dieser Kalender ist nicht mehr freigegeben.'));return;}
    if(!initial.event){openedInitial.current=key;setVisible([initial.calendar]);return;}
    const c=new AbortController();
    void api<Appointment>("/calendar/view/"+initial.calendar+"/events/"+initial.event+(initial.occurrence?"?"+new URLSearchParams({occurrence:initial.occurrence}):""),undefined,undefined,c.signal).then(event=>{
      if(!c.signal.aborted){openedInitial.current=key;selectDate(eventDay(event));editEvent(event);}
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[initial?.calendar,initial?.event,initial?.occurrence,calendars.length,ready]);
  function editCalendar(c?: CalendarInfo) { setCalendar(c || null); setCalendarName(c?.title || ""); setConfirmDelete(false); setPane("calendar"); }
  function refreshEvents() {cache.clear();requests.current.forEach(c=>c.abort());forceSource.current=true;setReload(old=>old+1);}
  const compare=pane==="event"?comparison:pane==="proposal"&&proposal?.state==="conflict"&&proposal.before&&proposal.compare_ref
    ?{...proposal.compare_ref,after:proposal.after,before:proposal.before}:undefined;
  function compareEvent(fresh:Appointment){
    if(!compare)return;
    const {after,before}=compare;
    setComparison(undefined);showEvent(fresh);
    const delta={title:after.title===before.title?fresh.title:after.title,
      location:after.location===before.location?fresh.location:after.location,
      description:after.description===before.description?fresh.description:after.description};
    const timingChanged=after.start!==before.start||after.end!==before.end;
    if(timingChanged)setAllDay(after.start.length===10);
    setEditing(current=>current&&({...current,...delta,...(timingChanged?{start:inputTime(after.start,fresh.timezone),
      end:after.end.length===10?shiftDay(after.end,-1):inputTime(after.end,fresh.timezone)}:{})}));
  }
  const foreign=!!calendar?.source&&calendar.source!=="native";
  const agendaEvents=events.filter(event=>overlaps(event,day(new Date(month.getFullYear(),month.getMonth(),1)),day(new Date(month.getFullYear(),month.getMonth()+1,1))));
  const archived = calendars.filter(c => c.archived), active = calendars.filter(c => c.role !== "invited" && !c.archived), invitations = calendars.filter(c => c.role === "invited");
  const back = <button type="button" onClick={()=>close()} disabled={busy}><ArrowLeft size={16} />{tr("Zur Kalenderübersicht")}</button>;
  function eventRow(event: Appointment) {
    const cal = calendars.find(c => c.id === event.calendar_id);
    return <div className="li-event" style={{borderColor:styled(event).color}} key={calendarIdentity(event)}><time>{new Date(eventDay(event) + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })} · {displayTime(event.start)}{event.start.length > 10 ? "–" + displayTime(event.end) : ""}</time><button disabled={busy} onClick={() => editEvent(event)}>{event.title}</button><p>{cal?.title}{event.location ? " · " + event.location : ""}</p>{!!eventStyles[event.id]?.labels.length&&<p className="li-event-labels">{eventStyles[event.id].labels.map(label=><span key={label}>{label}</span>)}</p>}</div>;
  }
  return <div className="lcalendar" ref={editor}>
    {error && <p className="error" role="alert">{error}</p>}{notice && <p className="li-notice" role="status">{notice}{undo&&<button disabled={busy} onClick={()=>void run(async()=>{const {before,after}=undo;if(undo.restore)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"/restore",{revision:after.revision});else if(undo.operation)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"/undo",{operation_id:undo.operation,revision:after.revision});else if(before)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id,eventBody({...before,revision:after.revision}),"PUT");else await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"?revision="+after.revision,undefined,"DELETE");setUndo(null);if(pane==="proposal")close(true);refreshEvents();setNotice(tr("Änderung zurückgenommen."));})}>{tr("Zurücknehmen")}</button>}</p>}
    {compare?<>{back}<CalendarCompare change={compare} proton={!!protonAccounts?.includes(calendars.find(c=>c.id===compare.calendar_id)?.account_id||"")} later={()=>{if(pane==="event")setComparison(undefined);else close(true);}} allowEdit={canCreate&&writeable(calendars.find(c=>c.id===compare.calendar_id))} choose={compareEvent} close={()=>{close(true);refreshEvents();}}/></>:pane==="find"?<CalendarFind canCreate={canCreate&&active.some(writeable)} calendars={active.filter(row=>visible.includes(row.id))} selected={selectedDay} close={()=>close()} onOpen={editEvent} onCreate={(start,duration)=>{const date=new Date(start);createAt(day(date),date.getHours()*60+date.getMinutes(),duration);}}/>:pane==="trash"?<CalendarTrash calendars={active.filter(localEditable)} close={()=>close()} updated={()=>{setUndo(null);setNotice(tr("Termin wiederhergestellt."));refreshEvents();}}/>:pane==="proposal"&&proposal?<>{back}<CalendarProposalReview value={proposal} canCreate={canCreate&&!busy} run={run} updated={async()=>{await refresh();refreshEvents();}}/></>
    : pane === "shares" && calendar ? <CalendarSharing calendar={calendar} close={()=>close()} />
    : pane === "calendar" ? <section className="li-editor">{back}<h2>{tr(calendar ? "Kalender bearbeiten" : "Neuer Kalender")}</h2>
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        const saved = calendar ? await api("/calendar/local/" + calendar.id, { title: calendarName, revision: calendar.revision }, "PUT") : await api("/calendar/local", { id: crypto.randomUUID(), title: calendarName });
        await refresh(); setVisible(old => [...new Set([...old, saved.id])]); close(true); setNotice(tr("Kalender gespeichert."));
      }); }}>
        <label>{tr("Kalendername")}<input required maxLength={100} value={calendarName} onChange={e => setCalendarName(e.target.value)} /></label>
        <p className="muted">{tr("Der Kalender ist zunächst privat. Du kannst ihn anschliessend mit anderen Lumen-Nutzern teilen.")}</p>
        <div className="inline-actions"><button type="button" onClick={()=>close()}>{tr("Abbrechen")}</button><button className="primary" disabled={busy || !canCreate}>{tr("Kalender speichern")}</button>
          {calendar && <button type="button" onClick={() => setConfirmDelete(true)}><Trash2 size={16} />{tr("Kalender entfernen")}</button>}</div>
        {confirmDelete && calendar && <div className="li-notice"><p>{tr("Kalender und Freigaben ausblenden? Die gespeicherten Termine bleiben erhalten.")}</p><button type="button" disabled={busy} onClick={() => void run(async () => { await api("/calendar/local/" + calendar.id, { title: calendar.title, revision: calendar.revision, archived: true }, "PUT"); await refresh(); close(true); })}>{tr("Kalender ausblenden")}</button></div>}
      </form></section>
    : pane === "event" && editing && calendar ? <section className="li-editor li-event-editor"><header className="li-event-heading"><button type="button" aria-label={tr("Zur Kalenderübersicht")} disabled={busy} onClick={()=>close()}><ArrowLeft size={20}/></button><h2>{tr(!writeable(calendar)||editing.external?.readonly ? "Termin ansehen" : editing.revision ? "Termin bearbeiten" : "Neuer Termin")}</h2></header>{(!writeable(calendar)||editing.external?.readonly) && <p className="li-notice">{tr("Dieser Termin ist nur zum Ansehen verfügbar. Anbieter-Serien, Einladungen und Löschungen im ursprünglichen Kalender bearbeiten.")}</p>}
      <form onInvalidCapture={e=>{const details=(e.target as HTMLElement).closest("details");if(details)details.open=true;}} onSubmit={e => { e.preventDefault(); void run(async () => {
        const preserve=(value:string,old?:string)=>old&&original?.timezone===editing.timezone&&inputTime(old,editing.timezone)===value?old:value;
        const body={...editing,start:allDay?editing.start:preserve(editing.start,original?.start),end:allDay?shiftDay(editing.end,1):preserve(editing.end,original?.end)};
        if(foreign){let change:CalendarProposal;
          try{change=await api<CalendarProposal>('/calendar/view/'+calendar.id+'/proposals',{...eventBody(body),id:seriesIntent.current.operation,path:editing.external?.path||'',etag:editing.external?.etag||''});}
          catch(e){
            if((e as {status?:number}).status!==409||!original?.external)throw e;
            setComparison({calendar_id:calendar.id,event_id:original.id,before:original,after:body});return;
          }
          close(true);setProposal(change);setPane('proposal');await refresh();return;}
        if(instance&&editScope!=="all")await saveSeries("save",{...body,calendar_id:calendar.id});else {
          const saved=editing.revision&&JSON.stringify(editing)===baseline&&original?original:await save({...body,calendar_id:calendar.id},original);
          if(pendingStyle?.id===editing.id){
            showEvent(saved);
            try{const prefs=await api<CalendarPreferences>("/inbox/preferences/calendar",{event_styles:{[saved.id]:pendingStyle.value}},"PATCH");setEventStyles(prefs.event_styles);setPendingStyle(null);}
            catch(error){setNotice(tr("Termin gespeichert. Farbe und Labels sind noch nicht gespeichert; bitte erneut speichern."));throw error;}
          }
          if(inviteAfterSave.current){inviteAfterSave.current=false;showEvent(saved);setInvitationOpen(true);refreshEvents();setNotice(tr('Termin gespeichert. Einladung jetzt vorbereiten.'));return;}
        }
        if(!instance||editScope!=="all"){setSelectedDay(editing.start.slice(0,10));setMonth(new Date(editing.start.slice(0,7)+"-01T12:00"));} close(true); refreshEvents(); setNotice(tr("Termin gespeichert."));
      }); }}>
        {instance&&<label>{tr("Änderungen gelten für")}<select value={editScope} disabled={busy} onChange={e=>scope(e.target.value as typeof editScope)}><option value="one">{tr("Nur diesen Termin")}</option><option value="following">{tr("Diesen und folgende Termine")}</option><option value="all">{tr("Die gesamte Serie")}</option></select></label>}
        {!instance&&editing.revision>0&&editing.repeat!=="none"&&!editing.series_closed&&<p className="li-notice">{tr("Du bearbeitest die gesamte Serie.")}</p>}
        {editing.series_closed&&<p className="li-notice">{tr("Diese ursprüngliche Serie wurde aufgeteilt. Ihr Inhalt und ihre Originalquelle bleiben hier erhalten.")}</p>}
        {editing.meeting && <p className="li-notice">{tr("Dieser Termin gehört zu einer Besprechung im Chat.")} {original?.can_move_meeting && !confirmDelete && !allDay && editing.repeat === "none"
          && movesMeeting(original.start, editing) && meetingMoves()} {(!!instance || !!editing.repeat && editing.repeat !== "none") && (
            instance?.can_move_meeting && editScope === "one" && !confirmDelete && !allDay
              && (!dirty || movesMeeting(instance.start, editing))
              ? meetingMoves()
              : tr("Änderungen an der Serie bleiben bei dir. Die Besprechung im Chat ändert sich nicht."))} <a href={"/?app=chat&chat="+editing.meeting.chat+"&meeting="+editing.meeting.id}>{tr("Besprechung öffnen")}</a></p>}
        {editing.source_id && <p className="li-notice">{tr("Inhalt aus der Mail kopiert. In einem geteilten Kalender können andere diesen Text sehen.")} <a href={"/?app=inbox&mail="+editing.source_id}>{tr("Originalmail öffnen")}</a></p>}
        <div className="li-event-layout"><fieldset className="li-event-main" disabled={busy || !writeable(calendar) || !canCreate || editing.series_closed || editing.external?.readonly}>
          <label className="li-event-title">{tr("Titel")}<input placeholder={tr("Worum geht es?")} required maxLength={foreign?500:200} value={editing.title} onChange={e => setEditing({ ...editing, title: e.target.value })} /></label>
          {!editing.revision && <label>{tr("Kalender")}<select value={calendar.id} onChange={e => {setCalendar(calendars.find(c => c.id === e.target.value)!);setEditing({...editing,calendar_id:e.target.value});}}>{active.filter(writeable).map(c => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>}
          <section className="li-event-section"><h3><Clock size={17}/>{tr("Zeit")}</h3><label className="check"><input type="checkbox" checked={allDay} onChange={e => { setAllDay(e.target.checked); setEditing({ ...editing,...calendarAllDay(editing.start,editing.end,e.target.checked) }); }} />{tr("Ganztägig")}</label>
          <div className="li-fields"><label>{tr("Beginn")}<input required type={allDay ? "date" : "datetime-local"} value={editing.start} onChange={e => moveStart(e.target.value)} /></label><div><label>{tr(allDay ? "Letzter Tag" : "Ende")}<input required type={allDay ? "date" : "datetime-local"} value={editing.end} aria-describedby={late?"event-end-late":undefined} ref={node => node?.setCustomValidity(late?tr(allDay?"Der letzte Tag liegt vor dem Beginn.":"Das Ende muss nach dem Beginn liegen."):"")} onChange={e => setEditing({ ...editing, end: e.target.value })} /></label>{late&&<p id="event-end-late" className="error" role="alert">{tr(allDay?"Der letzte Tag liegt vor dem Beginn.":"Das Ende muss nach dem Beginn liegen.")}</p>}</div></div>
          <details className="li-time-options"><summary>{tr("Dauer & Zeitzone")}</summary><div className="li-fields">{!allDay&&<label>{tr("Dauer in Minuten")}<input type="number" min={1} max={527040} value={durationMinutes||""} onChange={e=>{const duration=Number(e.target.value);if(duration>0)setEditing({...editing,end:new Date(+new Date(editing.start+"Z")+duration*60000).toISOString().slice(0,16)});}}/></label>}<label>{tr("Zeitzone")}<input required list="calendar-timezones" maxLength={100} value={editing.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone} onChange={e=>setEditing({...editing,timezone:e.target.value})}/><datalist id="calendar-timezones">{timeZones.map(zone=><option key={zone} value={zone}/>)}</datalist></label></div></details></section>
          <section className="li-event-section"><h3><MapPin size={17}/>{tr("Ort & Details")}</h3><label>{tr("Ort oder Besprechungslink")}<input maxLength={500} value={editing.location} onChange={e => setEditing({ ...editing, location: e.target.value })} /></label><label>{tr("Notiz")}<textarea rows={5} maxLength={12000} value={editing.description} onChange={e => setEditing({ ...editing, description: e.target.value })} /></label></section></fieldset><aside className="li-event-aside">{foreign&&<p className="muted">{tr("Serien, Erinnerungen, Teilnehmende und Löschungen im ursprünglichen Kalender verwalten.")}{!!editing.attendees?.length&&<><br/>{editing.attendees.join(", ")}</>}</p>}{!foreign&&<fieldset disabled={busy || !writeable(calendar) || !canCreate || editing.series_closed || editing.external?.readonly}><section className="li-event-section"><h3><Users size={17}/>{tr("Personen")}</h3>          <CalendarAttendees key={editing.id+":"+editScope} value={editing.attendees||[]} disabled={busy||foreign} onChange={attendees=>setEditing({...editing,attendees})}/><div>{editing.responses?.map(value=><p key={value.email}>{value.email} · {tr(value.status==="ACCEPTED"?"Zugesagt":value.status==="DECLINED"?"Abgesagt":"Vielleicht")}</p>)}</div><p className="muted">{tr("Einladung nach dem Speichern prüfen und senden.")}</p></section></fieldset>}<CalendarEventStyle key={editing.id} busy={busy||foreign&&!editing.revision||!!editing.revision&&dirty&&pendingStyle?.id!==editing.id} value={pendingStyle?.id===editing.id?pendingStyle.value:eventStyles[editing.id]||{color:null,labels:[]}} change={value=>{if(!editing.revision||pendingStyle?.id===editing.id)setPendingStyle({id:editing.id,value});else presentation({event_styles:{[editing.id]:value}});}}/>{foreign&&!editing.revision&&<p className="muted">{tr("Farbe und Labels nach der Übernahme in den verbundenen Kalender festlegen.")}</p>}{editing.revision>0&&editing.can_invite&&writeable(calendar)&&onCompose&&(!instance||editScope==="all")&&<CalendarInvitation expanded={invitationOpen} calendar={calendar.id} event={editing.id} revision={editing.revision} invited={!!editing.invitation?.organizer} onCompose={onCompose} disabled={busy||!canCreate||JSON.stringify(editing)!==baseline}/>}{!foreign&&<fieldset disabled={busy || !writeable(calendar) || !canCreate || editing.series_closed || editing.external?.readonly}><details className="li-event-repeat"><summary><RefreshCw size={17}/>{tr("Wiederholung & Erinnerung")}</summary><div><div className="li-fields"><label>{tr("Wiederholung")}<select disabled={foreign||!!instance&&editScope==="one"} value={editing.repeat||"none"} onChange={e=>setEditing({...editing,repeat:e.target.value as Appointment["repeat"],recurrence:e.target.value==="none"?emptyRecurrence():{...(editing.recurrence||emptyRecurrence()),weekdays:e.target.value==="weekly"?editing.recurrence?.weekdays||[]:[]}})}><option value="none">{tr("Nicht wiederholen")}</option><option value="daily">{tr("Täglich")}</option><option value="weekly">{tr("Wöchentlich")}</option><option value="monthly">{tr("Monatlich")}</option><option value="yearly">{tr("Jährlich")}</option></select></label><CalendarReminder disabled={foreign} key={editing.id+":"+editScope} minutes={editing.reminder_minutes||0} onChange={minutes=>setEditing({...editing,reminder_minutes:minutes})}/></div>
          {!!editing.reminder_minutes&&!notifyCalendar&&<p className="muted">{tr("Hinweise sind noch ausgeschaltet. Nach dem Speichern kannst du Terminerinnerungen in den Einstellungen aktivieren.")}</p>}
          {allDay&&!!editing.reminder_minutes&&<p className="muted">{tr("Bei ganztägigen Terminen gilt 00:00 Uhr in der Kalenderzeitzone als Beginn.")}</p>}
          {(!instance||editScope!=="one")&&editing.repeat&&editing.repeat!=="none"&&<CalendarRecurrence repeat={editing.repeat} value={editing.recurrence||emptyRecurrence()} start={editing.start} onChange={recurrence=>setEditing({...editing,recurrence})}/>}

          </div></details></fieldset>}
          {!!editing.revision && !foreign && <InChat kind="event" id={editing.id} title={editing.title} meeting={editing.meeting?.chat}/>}</aside></div>
          <fieldset disabled={busy || !writeable(calendar) || !canCreate || editing.series_closed || editing.external?.readonly}>{writeable(calendar) && <div className="inline-actions li-event-footer"><button className="primary" onClick={()=>{inviteAfterSave.current=false;}}>{tr(foreign?"Änderung prüfen":"Termin speichern")}</button>{!foreign&&onCompose&&(!editing.revision||editing.can_invite)&&(!instance||editScope==='all')&&<button type="submit" disabled={!editing.attendees?.length} onClick={()=>{inviteAfterSave.current=true;}}>{tr('Speichern und einladen')}</button>}{instance?.is_exception&&editScope==="one"&&<button type="button" onClick={()=>void run(async()=>{await saveSeries("reset");close(true);refreshEvents();setNotice(tr("Ausnahme zurückgesetzt."));})}>{tr("Ausnahme zurücksetzen")}</button>}{editing.revision > 0 && !foreign && <button type="button" onClick={() => setConfirmDelete(true)}><Trash2 size={16} />{tr("Termin löschen")}</button>}</div>}
          {confirmDelete && <div className="li-notice"><p>{tr("Diesen Termin in den Papierkorb verschieben?")}</p><button type="button" onClick={() => void run(async () => { if(instance&&editScope!=="all")await saveSeries("cancel");else{const removed=await api<Appointment>("/calendar/local/" + calendar.id + "/events/" + editing.id + "?revision=" + editing.revision, undefined, "DELETE");setUndo({before:original,after:removed,restore:true});}close(true);refreshEvents();setNotice(tr("Termin im Papierkorb.")); })}>{tr("Löschen bestätigen")}</button></div>}
        </fieldset>
      </form>{editing.revision>0&&editing.can_invite&&writeable(calendar)&&<><CalendarImport disabled={busy||!canCreate||JSON.stringify(editing)!==baseline} calendars={active.filter(localEditable)} event={editing} updated={()=>{close(true);refreshEvents();}}/></>}</section>
    : <>
      <div className="li-pagehead li-calendar-heading"><div><h2>{tr("Kalender")}</h2><p>{tr("Deine Zeit. Gemeinsam geplant.")}</p></div><div className="li-heading-actions">{onAutomation&&<button disabled={busy||!canCreate} onClick={onAutomation}>{tr("Vorbereitung automatisieren")}</button>}<button className="primary" disabled={busy || !canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={17}/>{tr("Neuer Termin")}</button></div></div>
      <div className="li-calendar-controls"><div className="li-month-heading"><button onClick={()=>selectDate(day(new Date()))}>{tr("Heute")}</button><div className="li-period-arrows"><button aria-label={tr(view==="day"?"Vorheriger Tag":view==="week"?"Vorherige Woche":"Vorheriger Monat")} onClick={()=>navigate(-1)}><ChevronLeft size={18}/></button><button aria-label={tr(view==="day"?"Nächster Tag":view==="week"?"Nächste Woche":"Nächster Monat")} onClick={()=>navigate(1)}><ChevronRight size={18}/></button></div><h3>{view==="day"?new Date(selectedDay+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"long",year:"numeric"}):view==="week"?new Date(calendarWeekStart(selectedDay,weekStart)+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"short"})+" – "+new Date(shiftDay(calendarWeekStart(selectedDay,weekStart),6)+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"short",year:"numeric"}):month.toLocaleDateString(locale(),{month:"long",year:"numeric"})}</h3></div><div className="segmented">{(["day", "week", "month", "agenda"] as const).map(v => <button key={v} aria-pressed={view === v} disabled={busy} onClick={() => presentation({view:v})}>{tr(v === "day"?"Tag":v === "week"?"Woche":v === "month" ? "Monat" : "Agenda")}</button>)}</div><details className="li-calendar-selection"><summary><CalendarDays size={16}/><span>{tr("Kalender")}{ready?<> · {visible.length}</>:" …"}</span><ChevronDown size={14}/></summary><div className="li-calendar-list">{active.map(c => <div className="li-inline" key={c.id}><label className="check"><input type="checkbox" checked={visible.includes(c.id)} onChange={e => presentation({visible:e.target.checked?[...visible,c.id]:visible.filter(id=>id!==c.id)})} disabled={busy} /><span className="li-calendar-dot" style={{background:color(c.id)}}/>{c.title}<small>{tr(c.source&&c.source!=="native"?c.rights_known===false?"Rechte beim Anbieter prüfen":c.role==="editor"?"Termine ändern":"Nur ansehen":c.role === "owner" ? "Dein Kalender" : c.role === "editor" ? "Gemeinsam bearbeiten" : "Nur ansehen")}</small></label>
          <select className="li-calendar-color" aria-label={tr("Farbe")+" · "+c.title} value={colors[c.id]||"mint"} disabled={busy} onChange={e=>presentation({colors:{[c.id]:e.target.value}})}>{Object.entries(colorNames).map(([value,label])=><option key={value} value={value}>{tr(label)}</option>)}</select>
          {c.source&&c.source!=="native"?<small>{c.source}</small>:c.role === "owner" ? <><button aria-label={tr("Kalender teilen") + " · " + c.title} onClick={() => { setCalendar(c); setPane("shares"); }}><Share2 size={16} /></button><button onClick={() => editCalendar(c)}>{tr("Verwalten")}</button></> : <button onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action: "leave" }); await refresh(); })}>{tr("Verlassen")}</button>}</div>)}
          <button disabled={busy || !canCreate} onClick={() => editCalendar()}><Plus size={16} />{tr("Kalender hinzufügen")}</button></div></details><button disabled={busy||!ready||!visible.length} aria-label={tr("Suchen & planen")} title={tr("Suchen & planen")} onClick={()=>setPane("find")}><Search size={18}/></button><details className="li-calendar-jump"><summary aria-label={tr("Zu Datum springen")} title={tr("Zu Datum springen")}><CalendarDays size={18}/></summary><label>{tr("Datum")}<input type="date" value={selectedDay} onChange={e=>selectDate(e.target.value)}/></label></details><details className="li-calendar-options"><summary aria-label={tr("Weitere Aktionen")}><MoreHorizontal size={18}/><span>{tr("Mehr")}</span></summary><div><button disabled={busy} onClick={() => void run(async () => { refreshEvents();await refresh(); })}><RefreshCw size={17}/>{tr("Aktualisieren")}</button><button disabled={busy||!canCreate||!active.some(localEditable)} onClick={()=>setPane("trash")}><Trash2 size={16}/>{tr("Papierkorb")}</button>{onAccounts&&<button disabled={busy} onClick={onAccounts}>{tr("Kalender verbinden")}</button>}{onSettings&&<button disabled={busy||!ready} onClick={onSettings}>{tr(notifyCalendar?"Erinnerungen aktiv":"Erinnerungen einrichten")}</button>}<CalendarOfflineCapture userId={userId} calendars={active.filter(c=>visible.includes(c.id))} events={events.filter(event=>overlaps(event,shownRange.start,shownRange.end))} {...shownRange} zone={zone} disabled={busy||loadingEvents||!!error||skipped>0} onSetup={onOffline}/>{canCreate&&active.some(localEditable)&&<CalendarImport calendars={active.filter(localEditable)} updated={refreshEvents}/>}
      {!!proposals.length&&<details className="li-form-section"><summary>{tr("Terminänderungen prüfen")} · {canCreate?pending.length:0}</summary>{proposals.map(p=><button className="li-draft-row" key={p.id} disabled={busy} onClick={()=>{setProposal(p);setPane("proposal");}}><strong>{p.after.title}</strong><small>{[calendarDateTime(p.after.start),tr(calendarProposalState(p))].join(" · ")}</small></button>)}</details>}{!!archived.length && <details className="li-notice"><summary>{tr("Ausgeblendete Kalender")}</summary>{archived.map(c=><div className="li-row" key={c.id}><strong>{c.title}</strong><button disabled={busy} onClick={()=>void run(async()=>{await api("/calendar/local/"+c.id,{title:c.title,revision:c.revision,archived:false},"PUT");await refresh();setVisible(old=>[...old,c.id]);})}>{tr("Wiederherstellen")}</button></div>)}</details>}</div></details></div>
      {skipped>0&&<p className="li-notice" role="status">{skipped===1?tr("1 Termin fehlt, weil Lumen ihn nicht lesen konnte."):tr("{0} Termine fehlen, weil Lumen sie nicht lesen konnte.").replace("{0}",String(skipped))}</p>}
      {!!sourceStand.length&&<p className="muted">{tr("Anbieterstand")}: {new Date(sourceStand.slice().sort()[0]).toLocaleString(locale(),{dateStyle:"short",timeStyle:"short"})} · {tr("wird im Hintergrund abgeglichen")}</p>}
      <>
        {!!invitations.length && <section className="li-invitations" aria-label={tr("Kalendereinladungen")}>{invitations.map(c => <div className="li-row" key={c.id}><div><strong>{c.title}</strong><p>{tr("Einladung von")} {c.owner_name} · {tr(c.invited_role==="editor"?"Gemeinsam bearbeiten":"Nur ansehen")}</p></div>{(["accept", "decline"] as const).map(action => <button key={action} disabled={busy} onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action }); await refresh(); if (action === "accept") setVisible(old => [...new Set([...old, c.id])]); })}>{tr(action === "accept" ? "Annehmen" : "Ablehnen")}</button>)}</div>)}</section>}


        {!ready ? <p role="status" className="li-empty">{tr("Kalender werden geladen …")}</p> : !active.length ? <div className="li-empty"><CalendarDays size={28} /><h3>{tr("Dein erster Kalender")}</h3><p>{tr("Privat beginnen und bei Bedarf einzelne Menschen einladen.")}</p><button className="primary" disabled={!canCreate || busy} onClick={() => editCalendar()}>{tr("Kalender anlegen")}</button></div>
        : <>
          {loadingEvents&&<p className="muted" role="status">{tr("Termine werden geladen …")}</p>}
          {view==="day"||view==="week"?<CalendarWeek events={events.map(styled)} selected={selectedDay} weekStart={weekStart} view={view} onSelect={selectDate} onOpen={event=>editEvent(event)} onSlot={createAt} onMove={moveEvent} canEdit={canEdit}/>: view === "agenda" ? agendaEvents.length ? agendaEvents.map(eventRow) : !loadingEvents&&<p className="li-empty">{tr("Keine Termine in diesem Monat.")}</p> : <div className="li-calendar-layout"><CalendarMonth events={events.map(styled)} month={month} selected={selectedDay} onSelect={(key,keyboard)=>keyboard?selectDate(key):setSelectedDay(key)} onCreate={canCreate&&active.some(writeable)?key=>createAt(key):undefined} weekStart={weekStart}/><aside className="li-agenda"><h3>{new Date(selectedDay + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })}</h3>{events.filter(e => overlaps(e,selectedDay)).map(eventRow)}{!loadingEvents && !events.some(e => overlaps(e,selectedDay)) && <p className="muted">{tr("Keine Termine an diesem Tag.")}</p>}<button disabled={!canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={16} />{tr("Termin hinzufügen")}</button><h3 className="li-next">{tr("Als Nächstes")}</h3>{events.filter(e => eventDay(e) > selectedDay).slice(0, 3).map(eventRow)}</aside></div>}</>}
      </>
    </>}
  </div>;
}
