import { useEffect, useRef, useState } from "react";
import { ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, Plus, RefreshCw, Share2, Trash2 } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { CalendarProposalReview,calendarProposalStates,type CalendarProposal } from "./calendar-proposal";
import {CalendarInvitation,CalendarImport,CalendarAttendees} from "./calendar-invitations";
import type {MailDraft} from "./inbox-composer";
import {CalendarFind} from "./calendar-find";
import {CalendarTrash} from "./calendar-trash";
import {CalendarReminder} from "./calendar-reminder";
import {calendarAllDay} from "./calendar-layout";
import {CalendarRecurrence,emptyRecurrence,type Recurrence} from "./calendar-recurrence";
import {CalendarWeek} from "./calendar-week";
import {calendarWeekStart,calendarIdentity} from "./calendar-layout";
import type { InboxScope } from "./inbox-chat";
import { CalendarSharing, type CalendarInfo } from "./calendar-sharing";
import "./inbox.css";

export type Appointment = { id: string; calendar_id: string; title: string; start: string; end: string; description: string; location: string; revision: number; source_id?: string | null; repeat?: "none" | "daily" | "weekly" | "monthly" | "yearly"; recurrence?:Recurrence; occurrence_key?:string; series_remaining?:number|null; is_exception?:boolean; series_closed?:boolean; series_parent?:string; timezone?: string; reminder_minutes?: number; attendees?: string[]; series_start?: string; series_end?: string;external?:{account_id:string;collection:string;path:string;etag:string;readonly?:boolean}; can_invite?:boolean;responses?:{email:string;status:string}[];invitation?:{uid:string;organizer:string;sequence:number;method:string} };
import { CalendarMonth,calendarDay as day,shiftCalendarDay as shiftDay,calendarInput as inputTime,calendarOverlaps as overlaps,calendarTime as displayTime } from "./calendar-month";
type CalendarPreferences = { view: "month" | "week" | "day" | "agenda"; visible: string[] | null; colors: Record<string,string> };
const timeZones=[...new Set(["UTC",Intl.DateTimeFormat().resolvedOptions().timeZone,...(typeof Intl.supportedValuesOf==="function"?Intl.supportedValuesOf("timeZone"):[])])];
const colorNames = {mint:"Mint",blue:"Blau",amber:"Bernstein",violet:"Violett",rose:"Rose"};
const eventBody=(event:Appointment)=>({id:event.id,revision:Math.max(1,event.revision),title:event.title,start:event.start,end:event.end,description:event.description,location:event.location,source_id:event.source_id||null,repeat:event.repeat||"none",timezone:event.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:event.reminder_minutes||0,attendees:(event.attendees||[]).filter(Boolean),recurrence:event.recurrence||emptyRecurrence(),local_time:true});
const eventDay=(e:Appointment)=>e.start.length===10?e.start:day(new Date(e.start));
const writeable = (c?: CalendarInfo) => c?.role === "owner" || c?.role === "editor";
const localEditable=(c:CalendarInfo)=>(!c.source||c.source==="native")&&writeable(c);

export function CalendarView({ canCreate, onDirty, onContext, source, initial,onSettings,onCompose,onAccounts }: { onAccounts?:()=>void;onCompose?:(draft:MailDraft)=>void;onSettings?:()=>void; canCreate: boolean; onDirty: (dirty: boolean) => void; onContext?:(scope:InboxScope)=>void; source?: import("./inbox-mail").InboxMessage; initial?:{calendar:string;event?:string} }) {
  const [calendars, setCalendars] = useState<CalendarInfo[]>([]), [visible, setVisible] = useState<string[]>([]);
  const [proposals,setProposals]=useState<CalendarProposal[]>([]),[proposal,setProposal]=useState<CalendarProposal|null>(null);
  const [events, setEvents] = useState<Appointment[]>([]);
  const [month, setMonth] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1));
  const [selectedDay, setSelectedDay] = useState(day(new Date()));
  const [view, setView] = useState<"month" | "week" | "day" | "agenda">("month");
  const [pane, setPane] = useState<"event" | "calendar" | "shares" | "proposal" | "trash" | "find" | null>(null);
  const [editing, setEditing] = useState<Appointment | null>(null), [calendar, setCalendar] = useState<CalendarInfo | null>(null);
  const [calendarName, setCalendarName] = useState(""), [allDay, setAllDay] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [original,setOriginal]=useState<Appointment|null>(null),[baseline,setBaseline]=useState(""),[undo,setUndo]=useState<{before:Appointment|null;after:Appointment;operation?:string;restore?:boolean}|null>(null);
  const [seriesBase,setSeriesBase]=useState<Appointment|null>(null),[instance,setInstance]=useState<Appointment|null>(null),[editScope,setEditScope]=useState<"one"|"following"|"all">("all");
  const seriesIntent=useRef({operation:crypto.randomUUID(),following:crypto.randomUUID()});
  const [weekStart, setWeekStart] = useState<"monday" | "sunday">("monday");
  const [ready,setReady]=useState(false),[notifyCalendar,setNotifyCalendar]=useState(false),[loadingEvents,setLoadingEvents]=useState(false),[colors,setColors]=useState<Record<string,string>>({});
  const generation = useRef(0), initialized = useRef(false), editor = useRef<HTMLDivElement>(null),openedSource=useRef(""),openedInitial=useRef("");
  const clockMinutes=editing?(+new Date(editing.end+"Z")-+new Date(editing.start+"Z"))/60000:0;
  const unchangedTimes=editing&&original&&editing.timezone===original.timezone&&editing.start===inputTime(original.start,editing.timezone)&&editing.end===inputTime(original.end,editing.timezone);
  const durationMinutes=clockMinutes>0?clockMinutes:unchangedTimes?Math.max(0,(+new Date(original.end)-+new Date(original.start))/60000):0;
  const dirty = (pane === "event" && writeable(calendar || undefined) && !editing?.external?.readonly && canCreate && JSON.stringify(editing)!==baseline) || (pane === "calendar" && calendarName!==(calendar?.title||""));
  useEffect(()=>onContext?.(editing?.revision?{area:"calendar",resource:editing.id,calendar:editing.calendar_id,title:editing.title}:{area:"calendar"}),[editing?.id,editing?.revision,onContext]);
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => { if (pane) editor.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [pane]);
  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function refresh() {
    const first = !initialized.current;
    const [rows,changes,prefs]=await Promise.all([api<CalendarInfo[]>("/calendar/overview?include_archived=true"),api<CalendarProposal[]>("/calendar/proposals"),api("/inbox/preferences/calendar")]);
    setProposals(changes);setProposal(old=>old?changes.find(p=>p.id===old.id)||null:null);
    setCalendars(rows);
    const allowed=rows.filter(c=>c.role!=="invited"&&!c.archived).map(c=>c.id);
    setWeekStart(prefs.week_start);setNotifyCalendar(prefs.notify_calendar);setColors(prefs.colors||{});if(first&&prefs.view)setView(prefs.view);
    setVisible(old=>(first?prefs?.visible??allowed:old).filter((id:string)=>allowed.includes(id)));
    initialized.current=true;setReady(true);
  }
  useEffect(() => { void run(refresh); }, []);
  function presentation(patch:Partial<CalendarPreferences>){void run(async()=>{const saved=await api<CalendarPreferences>("/inbox/preferences/calendar",patch,"PATCH");setColors(saved.colors);if(patch.visible!==undefined)setVisible(saved.visible||[]);if(patch.view)setView(patch.view);});}
  function selectDate(key:string){if(!key)return;setSelectedDay(key);setMonth(new Date(key.slice(0,7)+"-01T12:00"));}
  function navigate(amount:number){if(view==="day"||view==="week")selectDate(shiftDay(selectedDay,amount*(view==="week"?7:1)));else selectDate(day(new Date(month.getFullYear(),month.getMonth()+amount,1)));}
  const color=(id:string)=>"var(--calendar-"+(colors[id]||"mint")+")";
  useEffect(() => {
    const token = ++generation.current;
    if (!ready) return;
    const offset = weekStart==="monday"?(month.getDay()+6)%7:month.getDay();
    const start = day(new Date(month.getFullYear(),month.getMonth(),-offset)), end = day(new Date(month.getFullYear(),month.getMonth(),44-offset));
    setEvents([]);setLoadingEvents(true);
    let remoteQueue=Promise.resolve<Appointment[]>([]);
    const read=async(id:string)=>{
      const rows: Appointment[] = []; let cursor: string | null = null;
      do {
        const result: { items: Appointment[]; next: string | null } = await api("/calendar/view/" + id + "/events?start=" + start + "&end=" + end + "&timezone="+encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)+(cursor ? "&after=" + cursor : ""));
        rows.push(...result.items); cursor = result.next;
        if (token !== generation.current) return [];
      } while (cursor);
      return rows;
    };
    void Promise.all(visible.map(id=>{if(!calendars.find(row=>row.id===id)?.source||calendars.find(row=>row.id===id)?.source==='native')return read(id);remoteQueue=remoteQueue.then(()=>read(id));return remoteQueue;})).then(groups => { if (token === generation.current) setEvents(groups.flat().sort((a, b) => a.start.localeCompare(b.start))); })
      .catch(e => { if (token === generation.current) setError((e as Error).message); }).finally(()=>{if(token===generation.current)setLoadingEvents(false);});
    return () => { generation.current++; };
  }, [visible, month, view, weekStart, ready]);
  function close(force=false) {if(!force&&dirty&&!confirm(tr("Ungespeicherte Eingaben verwerfen?")))return;setPane(null);setEditing(null);setConfirmDelete(false);setOriginal(null);setSeriesBase(null);setInstance(null);}
  async function save(event:Appointment,before:Appointment|null){
    const saved=await api<Appointment>("/calendar/local/"+event.calendar_id+"/events"+(event.revision?"/"+event.id:""),eventBody(event),event.revision?"PUT":"POST");
    setUndo({before,after:saved});return saved;
  }
  function moveEvent(event:Appointment,key:string,minutes:number){
    const start=new Date(key+"T00:00");start.setMinutes(minutes);
    const moved={...event,start:start.toISOString(),end:new Date(+start+(+new Date(event.end)-+new Date(event.start))).toISOString()};
    void run(async()=>{await save(moved,event);refreshEvents();setNotice(tr("Termin verschoben."));});
  }
  function createAt(key:string,minutes=540,duration=30){if(!canCreate||!calendars.some(writeable)||busy)return;selectDate(key);editEvent(undefined,key,minutes,duration);}
  function canEdit(event:Appointment){return !busy&&canCreate&&writeable(calendars.find(c=>c.id===event.calendar_id))&&!event.external&&(!event.repeat||event.repeat==="none");}
  function editEvent(event?:Appointment,key=selectedDay,minutes=540,duration=30){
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
    if(!initial||!calendars.length||openedInitial.current===initial.calendar+":"+(initial.event||""))return;
    if(!initial.event){openedInitial.current=initial.calendar+":";setVisible([initial.calendar]);setView("agenda");return;}
    const c=new AbortController();
    void api<Appointment>("/calendar/view/"+initial.calendar+"/events/"+initial.event,undefined,undefined,c.signal).then(event=>{
      if(!c.signal.aborted){openedInitial.current=initial.calendar+":"+initial.event;editEvent(event);}
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[initial?.calendar,initial?.event,calendars.length]);
  function editCalendar(c?: CalendarInfo) { setCalendar(c || null); setCalendarName(c?.title || ""); setConfirmDelete(false); setPane("calendar"); }
  function refreshEvents() { setVisible(old => [...old]); }
  const foreign=!!calendar?.source&&calendar.source!=="native";
  const archived = calendars.filter(c => c.archived), active = calendars.filter(c => c.role !== "invited" && !c.archived), invitations = calendars.filter(c => c.role === "invited");
  const back = <button type="button" onClick={()=>close()} disabled={busy}><ArrowLeft size={16} />{tr("Zur Kalenderübersicht")}</button>;
  function eventRow(event: Appointment) {
    const cal = calendars.find(c => c.id === event.calendar_id);
    return <div className="li-event" style={{borderColor:color(event.calendar_id)}} key={calendarIdentity(event)}><time>{new Date(eventDay(event) + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })} · {displayTime(event.start)}{event.start.length > 10 ? "–" + displayTime(event.end) : ""}</time><button disabled={busy} onClick={() => editEvent(event)}>{event.title}</button><p>{cal?.title}{event.location ? " · " + event.location : ""}</p></div>;
  }
  return <div className="lcalendar" ref={editor}>
    {error && <p className="error" role="alert">{error}</p>}{notice && <p className="li-notice" role="status">{notice}{undo&&<button disabled={busy} onClick={()=>void run(async()=>{const {before,after}=undo;if(undo.restore)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"/restore",{revision:after.revision});else if(undo.operation)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"/undo",{operation_id:undo.operation,revision:after.revision});else if(before)await api("/calendar/local/"+after.calendar_id+"/events/"+after.id,eventBody({...before,revision:after.revision}),"PUT");else await api("/calendar/local/"+after.calendar_id+"/events/"+after.id+"?revision="+after.revision,undefined,"DELETE");setUndo(null);refreshEvents();setNotice(tr("Änderung zurückgenommen."));})}>{tr("Rückgängig")}</button>}</p>}
    {pane==="find"?<CalendarFind canCreate={canCreate&&active.some(writeable)} calendars={active.filter(row=>visible.includes(row.id))} selected={selectedDay} close={()=>close()} onOpen={editEvent} onCreate={(start,duration)=>{const date=new Date(start);createAt(day(date),date.getHours()*60+date.getMinutes(),duration);}}/>:pane==="trash"?<CalendarTrash calendars={active.filter(localEditable)} close={()=>close()} updated={()=>{setUndo(null);setNotice(tr("Termin wiederhergestellt."));refreshEvents();}}/>:pane==="proposal"&&proposal?<>{back}<CalendarProposalReview value={proposal} canCreate={canCreate&&!busy} run={run} updated={async()=>{await refresh();refreshEvents();}}/></>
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
    : pane === "event" && editing && calendar ? <section className="li-editor">{back}<h2>{tr(!writeable(calendar)||editing.external?.readonly ? "Termin ansehen" : editing.revision ? "Termin bearbeiten" : "Neuer Termin")}</h2>{(!writeable(calendar)||editing.external?.readonly) && <p className="li-notice">{tr("Dieser Termin ist nur zum Ansehen verfügbar. Anbieter-Serien, Einladungen und Löschungen im ursprünglichen Kalender bearbeiten.")}</p>}
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        const preserve=(value:string,old?:string)=>old&&original?.timezone===editing.timezone&&inputTime(old,editing.timezone)===value?old:value;
        const body={...editing,start:allDay?editing.start:preserve(editing.start,original?.start),end:allDay?shiftDay(editing.end,1):preserve(editing.end,original?.end)};
        if(foreign){const change=await api<CalendarProposal>('/calendar/view/'+calendar.id+'/proposals',{...eventBody(body),id:seriesIntent.current.operation,path:editing.external?.path||'',etag:editing.external?.etag||''});close(true);setProposal(change);setPane('proposal');await refresh();return;}
        if(instance&&editScope!=="all")await saveSeries("save",{...body,calendar_id:calendar.id});else await save({...body,calendar_id:calendar.id},original);
        if(!instance||editScope!=="all"){setSelectedDay(editing.start.slice(0,10));setMonth(new Date(editing.start.slice(0,7)+"-01T12:00"));} close(true); refreshEvents(); setNotice(tr("Termin gespeichert."));
      }); }}>
        {instance&&<label>{tr("Änderungen gelten für")}<select value={editScope} disabled={busy} onChange={e=>scope(e.target.value as typeof editScope)}><option value="one">{tr("Nur diesen Termin")}</option><option value="following">{tr("Diesen und folgende Termine")}</option><option value="all">{tr("Die gesamte Serie")}</option></select></label>}
        {!instance&&editing.revision>0&&editing.repeat!=="none"&&!editing.series_closed&&<p className="li-notice">{tr("Du bearbeitest die gesamte Serie.")}</p>}
        {editing.series_closed&&<p className="li-notice">{tr("Diese ursprüngliche Serie wurde aufgeteilt. Ihr Inhalt und ihre Originalquelle bleiben hier erhalten.")}</p>}
        {editing.source_id && <p className="li-notice">{tr("Inhalt aus der Mail kopiert. In einem geteilten Kalender können andere diesen Text sehen.")} <a href={"/?app=inbox&mail="+editing.source_id}>{tr("Originalmail öffnen")}</a></p>}
        <fieldset disabled={busy || !writeable(calendar) || !canCreate || editing.series_closed || editing.external?.readonly}>
          <label>{tr("Titel")}<input required maxLength={foreign?500:200} value={editing.title} onChange={e => setEditing({ ...editing, title: e.target.value })} /></label>
          {!editing.revision && <label>{tr("Kalender")}<select value={calendar.id} onChange={e => {setCalendar(calendars.find(c => c.id === e.target.value)!);setEditing({...editing,calendar_id:e.target.value});}}>{active.filter(writeable).map(c => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>}
          <label className="check"><input type="checkbox" checked={allDay} onChange={e => { setAllDay(e.target.checked); setEditing({ ...editing,...calendarAllDay(editing.start,editing.end,e.target.checked) }); }} />{tr("Ganztägig")}</label>
          <div className="li-fields"><label>{tr("Beginn")}<input required type={allDay ? "date" : "datetime-local"} value={editing.start} onChange={e => setEditing({ ...editing, start: e.target.value })} /></label><label>{tr(allDay ? "Letzter Tag" : "Ende")}<input required type={allDay ? "date" : "datetime-local"} value={editing.end} onChange={e => setEditing({ ...editing, end: e.target.value })} /></label></div>
          <div className="li-fields">{!allDay&&<label>{tr("Dauer in Minuten")}<input type="number" min={1} max={527040} value={durationMinutes||0} onChange={e=>{const duration=Number(e.target.value);if(duration>0)setEditing({...editing,end:new Date(+new Date(editing.start+"Z")+duration*60000).toISOString().slice(0,16)});}}/></label>}<label>{tr("Zeitzone")}<input required list="calendar-timezones" maxLength={100} value={editing.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone} onChange={e=>setEditing({...editing,timezone:e.target.value})}/><datalist id="calendar-timezones">{timeZones.map(zone=><option key={zone} value={zone}/>)}</datalist></label></div>
          <label>{tr("Ort oder Besprechungslink")}<input maxLength={500} value={editing.location} onChange={e => setEditing({ ...editing, location: e.target.value })} /></label><label>{tr("Notiz")}<textarea rows={5} maxLength={12000} value={editing.description} onChange={e => setEditing({ ...editing, description: e.target.value })} /></label>
          {foreign?<p className="muted">{tr("Serien, Erinnerungen, Teilnehmende und Löschungen im ursprünglichen Kalender verwalten.")}{!!editing.attendees?.length&&<><br/>{editing.attendees.join(", ")}</>}</p>:<>
          <div className="li-fields"><label>{tr("Wiederholung")}<select disabled={foreign||!!instance&&editScope==="one"} value={editing.repeat||"none"} onChange={e=>setEditing({...editing,repeat:e.target.value as Appointment["repeat"],recurrence:e.target.value==="none"?emptyRecurrence():{...(editing.recurrence||emptyRecurrence()),weekdays:e.target.value==="weekly"?editing.recurrence?.weekdays||[]:[]}})}><option value="none">{tr("Nicht wiederholen")}</option><option value="daily">{tr("Täglich")}</option><option value="weekly">{tr("Wöchentlich")}</option><option value="monthly">{tr("Monatlich")}</option><option value="yearly">{tr("Jährlich")}</option></select></label><CalendarReminder disabled={foreign} key={editing.id+":"+editScope} minutes={editing.reminder_minutes||0} onChange={minutes=>setEditing({...editing,reminder_minutes:minutes})}/></div>
          {!!editing.reminder_minutes&&!notifyCalendar&&<p className="muted">{tr("Hinweise sind noch ausgeschaltet. Nach dem Speichern kannst du Terminerinnerungen in den Einstellungen aktivieren.")}</p>}
          {allDay&&!!editing.reminder_minutes&&<p className="muted">{tr("Bei ganztägigen Terminen gilt 00:00 Uhr in der Kalenderzeitzone als Beginn.")}</p>}
          {(!instance||editScope!=="one")&&editing.repeat&&editing.repeat!=="none"&&<CalendarRecurrence repeat={editing.repeat} value={editing.recurrence||emptyRecurrence()} start={editing.start} onChange={recurrence=>setEditing({...editing,recurrence})}/>}
          <CalendarAttendees key={editing.id+":"+editScope} value={editing.attendees||[]} disabled={busy||foreign} onChange={attendees=>setEditing({...editing,attendees})}/><div>{editing.responses?.map(value=><p key={value.email}>{value.email} · {tr(value.status==="ACCEPTED"?"Zugesagt":value.status==="DECLINED"?"Abgesagt":"Vielleicht")}</p>)}</div><p className="muted">{tr("Teilnehmende werden im Termin vermerkt. Es werden keine Einladungsmails automatisch versendet.")}</p>
          </>}
          {writeable(calendar) && <div className="inline-actions"><button className="primary">{tr(foreign?"Änderung prüfen":"Termin speichern")}</button>{instance?.is_exception&&editScope==="one"&&<button type="button" onClick={()=>void run(async()=>{await saveSeries("reset");close(true);refreshEvents();setNotice(tr("Ausnahme zurückgesetzt."));})}>{tr("Ausnahme zurücksetzen")}</button>}{editing.revision > 0 && !foreign && <button type="button" onClick={() => setConfirmDelete(true)}><Trash2 size={16} />{tr("Termin löschen")}</button>}</div>}
          {confirmDelete && <div className="li-notice"><p>{tr("Diesen Termin in den Papierkorb verschieben?")}</p><button type="button" onClick={() => void run(async () => { if(instance&&editScope!=="all")await saveSeries("cancel");else{const removed=await api<Appointment>("/calendar/local/" + calendar.id + "/events/" + editing.id + "?revision=" + editing.revision, undefined, "DELETE");setUndo({before:original,after:removed,restore:true});}close(true);refreshEvents();setNotice(tr("Termin im Papierkorb.")); })}>{tr("Löschen bestätigen")}</button></div>}
        </fieldset>
      </form>{editing.revision>0&&editing.can_invite&&writeable(calendar)&&<><CalendarImport disabled={busy||!canCreate||JSON.stringify(editing)!==baseline} calendars={active.filter(localEditable)} event={editing} updated={()=>{close(true);refreshEvents();}}/>{onCompose&&(!instance||editScope==="all")&&<CalendarInvitation calendar={calendar.id} event={editing.id} revision={editing.revision} invited={!!editing.invitation?.organizer} onCompose={onCompose} disabled={busy||!canCreate||JSON.stringify(editing)!==baseline}/>}</>}</section>
    : <>
      <div className="li-pagehead"><div><h2>{tr("Kalender")}</h2><p>{tr("Deine Zeit. Gemeinsam geplant.")}</p></div><button className="primary" disabled={busy || !canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={16} />{tr("Neuer Termin")}</button></div>
      <div className="li-toolbar"><div className="segmented">{(["day", "week", "month", "agenda"] as const).map(v => <button key={v} aria-pressed={view === v} disabled={busy} onClick={() => presentation({view:v})}>{tr(v === "day"?"Tag":v === "week"?"Woche":v === "month" ? "Monat" : "Agenda")}</button>)}</div><button disabled={busy} aria-label={tr("Kalender aktualisieren")} onClick={() => void run(async () => { await refresh(); refreshEvents(); })}><RefreshCw size={16} /></button><button disabled={busy||!ready||!visible.length} onClick={()=>setPane("find")}>{tr("Suchen & planen")}</button><button disabled={busy||!canCreate||!active.some(localEditable)} onClick={()=>setPane("trash")}><Trash2 size={16}/>{tr("Papierkorb")}</button>{onAccounts&&<button disabled={busy} onClick={onAccounts}>{tr("Kalender verbinden")}</button>}{onSettings&&<button disabled={busy||!ready} onClick={onSettings}>{tr(notifyCalendar?"Erinnerungen aktiv":"Erinnerungen einrichten")}</button>}</div>
      {canCreate&&active.some(localEditable)&&<CalendarImport calendars={active.filter(localEditable)} updated={refreshEvents}/>}
      {!!proposals.length&&<details className="li-form-section"><summary>{tr("Terminänderungen prüfen")} · {proposals.filter(p=>p.state==="pending").length}</summary>{proposals.map(p=><button className="li-draft-row" key={p.id} disabled={busy} onClick={()=>{setProposal(p);setPane("proposal");}}><span>{p.after.title}</span><small>{tr(calendarProposalStates[p.state]||p.state)}</small></button>)}</details>}
      <>
        {!!invitations.length && <section className="li-invitations" aria-label={tr("Kalendereinladungen")}>{invitations.map(c => <div className="li-row" key={c.id}><div><strong>{c.title}</strong><p>{tr("Einladung von")} {c.owner_name} · {tr(c.invited_role==="editor"?"Gemeinsam bearbeiten":"Nur ansehen")}</p></div>{(["accept", "decline"] as const).map(action => <button key={action} disabled={busy} onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action }); await refresh(); if (action === "accept") setVisible(old => [...new Set([...old, c.id])]); })}>{tr(action === "accept" ? "Annehmen" : "Ablehnen")}</button>)}</div>)}</section>}
        <details className="li-calendar-selection"><summary>{tr("Kalender")}{ready?<> · {visible.length} {tr("ausgewählt")}</>:" …"}<span>{active.filter(c=>visible.includes(c.id)).map(c=>c.title).join(", ")}</span></summary><div className="li-calendar-list">{active.map(c => <div className="li-inline" key={c.id}><label className="check"><input type="checkbox" checked={visible.includes(c.id)} onChange={e => presentation({visible:e.target.checked?[...visible,c.id]:visible.filter(id=>id!==c.id)})} disabled={busy} /><span className="li-calendar-dot" style={{background:color(c.id)}}/>{c.title}<small>{tr(c.source&&c.source!=="native"?c.role==="editor"?"Termine ändern":"Nur ansehen":c.role === "owner" ? "Dein Kalender" : c.role === "editor" ? "Gemeinsam bearbeiten" : "Nur ansehen")}</small></label>
          <select className="li-calendar-color" aria-label={tr("Farbe")+" · "+c.title} value={colors[c.id]||"mint"} disabled={busy} onChange={e=>presentation({colors:{[c.id]:e.target.value}})}>{Object.entries(colorNames).map(([value,label])=><option key={value} value={value}>{tr(label)}</option>)}</select>
          {c.source&&c.source!=="native"?<small>{c.source}</small>:c.role === "owner" ? <><button aria-label={tr("Kalender teilen") + " · " + c.title} onClick={() => { setCalendar(c); setPane("shares"); }}><Share2 size={16} /></button><button onClick={() => editCalendar(c)}>{tr("Verwalten")}</button></> : <button onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action: "leave" }); await refresh(); })}>{tr("Verlassen")}</button>}</div>)}
          <button disabled={busy || !canCreate} onClick={() => editCalendar()}><Plus size={16} />{tr("Kalender hinzufügen")}</button></div></details>
        {!!archived.length && <details className="li-notice"><summary>{tr("Ausgeblendete Kalender")}</summary>{archived.map(c=><div className="li-row" key={c.id}><strong>{c.title}</strong><button disabled={busy} onClick={()=>void run(async()=>{await api("/calendar/local/"+c.id,{title:c.title,revision:c.revision,archived:false},"PUT");await refresh();setVisible(old=>[...old,c.id]);})}>{tr("Wiederherstellen")}</button></div>)}</details>}
        {!ready ? <p role="status" className="li-empty">{tr("Kalender werden geladen …")}</p> : !active.length ? <div className="li-empty"><CalendarDays size={28} /><h3>{tr("Dein erster Kalender")}</h3><p>{tr("Privat beginnen und bei Bedarf einzelne Menschen einladen.")}</p><button className="primary" disabled={!canCreate || busy} onClick={() => editCalendar()}>{tr("Kalender anlegen")}</button></div>
        : <><div className="li-month-heading"><button onClick={()=>selectDate(day(new Date()))}>{tr("Heute")}</button><button aria-label={tr(view==="day"?"Vorheriger Tag":view==="week"?"Vorherige Woche":"Vorheriger Monat")} onClick={()=>navigate(-1)}><ChevronLeft size={18}/></button><h3>{view==="day"?new Date(selectedDay+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"long",year:"numeric"}):view==="week"?new Date(calendarWeekStart(selectedDay,weekStart)+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"short"})+" – "+new Date(shiftDay(calendarWeekStart(selectedDay,weekStart),6)+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"short",year:"numeric"}):month.toLocaleDateString(locale(),{month:"long",year:"numeric"})}</h3><button aria-label={tr(view==="day"?"Nächster Tag":view==="week"?"Nächste Woche":"Nächster Monat")} onClick={()=>navigate(1)}><ChevronRight size={18}/></button><label className="li-date-jump">{tr("Datum")}<input type="date" value={selectedDay} onChange={e=>selectDate(e.target.value)}/></label></div>
          {loadingEvents&&<p className="muted" role="status">{tr("Termine werden geladen …")}</p>}
          {view==="day"||view==="week"?<CalendarWeek events={events.map(e=>({...e,color:color(e.calendar_id)}))} selected={selectedDay} weekStart={weekStart} view={view} onSelect={selectDate} onOpen={event=>editEvent(event)} onSlot={createAt} onMove={moveEvent} canEdit={canEdit}/>: view === "agenda" ? events.length ? events.map(eventRow) : !loadingEvents&&<p className="li-empty">{tr("Keine Termine in diesem Monat.")}</p> : <div className="li-calendar-layout"><CalendarMonth events={events.map(e=>({...e,color:color(e.calendar_id)}))} month={month} selected={selectedDay} onSelect={(key,keyboard)=>keyboard?selectDate(key):setSelectedDay(key)} onCreate={canCreate&&active.some(writeable)?key=>createAt(key):undefined} weekStart={weekStart}/><aside className="li-agenda"><h3>{new Date(selectedDay + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })}</h3>{events.filter(e => overlaps(e,selectedDay)).map(eventRow)}{!loadingEvents && !events.some(e => overlaps(e,selectedDay)) && <p className="muted">{tr("Keine Termine an diesem Tag.")}</p>}<button disabled={!canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={16} />{tr("Termin hinzufügen")}</button><h3 className="li-next">{tr("Als Nächstes")}</h3>{events.filter(e => eventDay(e) > selectedDay).slice(0, 3).map(eventRow)}</aside></div>}</>}
      </>
    </>}
  </div>;
}
