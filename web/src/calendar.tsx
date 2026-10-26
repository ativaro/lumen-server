import { useEffect, useRef, useState } from "react";
import { ArrowLeft, CalendarDays, ChevronLeft, ChevronRight, Plus, RefreshCw, Share2, Trash2 } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { CalDAVCalendar } from "./calendar-dav";
import { CalendarSharing, type CalendarInfo } from "./calendar-sharing";
import "./inbox.css";

type Appointment = { id: string; calendar_id: string; title: string; start: string; end: string; description: string; location: string; revision: number; source_id?: string | null; repeat?: "none" | "weekly" | "monthly"; timezone?: string; reminder_minutes?: number; attendees?: string[]; series_start?: string; series_end?: string };
const day = (d: Date) => [d.getFullYear(), String(d.getMonth() + 1).padStart(2, "0"), String(d.getDate()).padStart(2, "0")].join("-");
const inputTime = (text: string) => text.length === 10 ? text : new Date(new Date(text).getTime() - new Date(text).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
const eventDay = (e: Appointment) => e.start.length === 10 ? e.start : day(new Date(e.start));
const shiftDay = (text: string, amount: number) => { const d=new Date(text+"T12:00");d.setDate(d.getDate()+amount);return day(d); };
const overlaps = (e: Appointment, key: string) => e.start.length===10 ? e.start<=key && e.end>key : new Date(e.start)<new Date(shiftDay(key,1)+"T00:00") && new Date(e.end)>new Date(key+"T00:00");
const displayTime = (text: string) => text.length === 10 ? tr("Ganztägig") : new Date(text).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const writeable = (c?: CalendarInfo) => c?.role === "owner" || c?.role === "editor";

export function CalendarView({ canCreate, onDirty, source, initial }: { canCreate: boolean; onDirty: (dirty: boolean) => void; source?: import("./inbox-mail").InboxMessage; initial?:{calendar:string;event:string} }) {
  const [calendars, setCalendars] = useState<CalendarInfo[]>([]), [visible, setVisible] = useState<string[]>([]);
  const [events, setEvents] = useState<Appointment[]>([]);
  const [month, setMonth] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1));
  const [selectedDay, setSelectedDay] = useState(day(new Date()));
  const [view, setView] = useState<"month" | "agenda" | "dav">("month");
  const [pane, setPane] = useState<"event" | "calendar" | "shares" | null>(null);
  const [editing, setEditing] = useState<Appointment | null>(null), [calendar, setCalendar] = useState<CalendarInfo | null>(null);
  const [calendarName, setCalendarName] = useState(""), [allDay, setAllDay] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [weekStart, setWeekStart] = useState<"monday" | "sunday">("monday");
  const [davDirty, setDavDirty] = useState(false);
  const generation = useRef(0), initialized = useRef(false), editor = useRef<HTMLDivElement>(null);
  const dirty = pane === "event" || pane === "calendar";
  useEffect(() => { onDirty(dirty || davDirty); return () => onDirty(false); }, [dirty, davDirty, onDirty]);
  useEffect(() => { if (pane) editor.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [pane]);
  async function run(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function refresh() {
    const rows: CalendarInfo[] = await api("/calendar/local?include_archived=true");
    setCalendars(rows);
    const first = !initialized.current; initialized.current = true;
    setVisible(old => first ? rows.filter(c => c.role !== "invited" && !c.archived).map(c => c.id) : old.filter(id => rows.some(c => c.id === id && c.role !== "invited" && !c.archived)));
  }
  useEffect(() => { void run(refresh); void api("/inbox/preferences").then(p=>setWeekStart(p.week_start)).catch(e=>setError(e.message)); }, []);
  useEffect(() => {
    const token = ++generation.current;
    if (view === "dav") return;
    const offset = weekStart==="monday"?(month.getDay()+6)%7:month.getDay();
    const start = day(new Date(month.getFullYear(),month.getMonth(),-offset)), end = day(new Date(month.getFullYear(),month.getMonth(),44-offset));
    setEvents([]);
    void Promise.all(visible.map(async id => {
      const rows: Appointment[] = []; let cursor: string | null = null;
      do {
        const result: { items: Appointment[]; next: string | null } = await api("/calendar/local/" + id + "/events?start=" + start + "&end=" + end + (cursor ? "&after=" + cursor : ""));
        rows.push(...result.items); cursor = result.next;
        if (token !== generation.current) return [];
      } while (cursor);
      return rows;
    })).then(groups => { if (token === generation.current) setEvents(groups.flat().sort((a, b) => a.start.localeCompare(b.start))); })
      .catch(e => { if (token === generation.current) setError((e as Error).message); });
    return () => { generation.current++; };
  }, [visible, month, view, weekStart]);
  function close() { setPane(null); setEditing(null); setConfirmDelete(false); }
  function editEvent(event?: Appointment) {
    const target = event ? calendars.find(c => c.id === event.calendar_id) : calendars.find(writeable);
    if (!target) { setNotice(tr("Lege zuerst einen Kalender an oder lass dir Bearbeitungsrechte geben.")); return; }
    setCalendar(target); setAllDay(event?.start.length === 10); setConfirmDelete(false);
    const beginning = event?.series_start || event?.start, ending = event?.series_end || event?.end;
    setEditing(event ? { ...event, start: inputTime(beginning!), end: ending!.length===10 ? shiftDay(ending!,-1) : inputTime(ending!) } : {
      id: crypto.randomUUID(), calendar_id: target.id, title: "", start: selectedDay + "T09:00", end: selectedDay + "T09:30", description: "", location: "", revision: 0, repeat:"none",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:0,attendees:[],
    }); setPane("event");
  }
  useEffect(() => {
    if (!source || !calendars.length) return;
    const target=calendars.find(writeable);
    if (!target) {setNotice(tr("Lege zuerst einen Kalender an oder lass dir Bearbeitungsrechte geben."));return;}
    setCalendar(target);setAllDay(false);setEditing({id:crypto.randomUUID(),calendar_id:target.id,title:source.subject.slice(0,200),start:selectedDay+"T09:00",end:selectedDay+"T09:30",description:(source.body||"").slice(0,12000),location:"",revision:0,source_id:source.reference_id,repeat:"none",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:0,attendees:[]});setPane("event");
  }, [source?.reference_id, calendars.length]);
  useEffect(()=>{
    if(!initial||!calendars.length)return;
    const c=new AbortController();
    void api<Appointment>("/calendar/local/"+initial.calendar+"/events/"+initial.event,undefined,undefined,c.signal).then(event=>{
      if(!c.signal.aborted)editEvent(event);
    }).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[initial?.calendar,initial?.event,calendars.length]);
  function editCalendar(c?: CalendarInfo) { setCalendar(c || null); setCalendarName(c?.title || ""); setConfirmDelete(false); setPane("calendar"); }
  function refreshEvents() { setVisible(old => [...old]); }
  const archived = calendars.filter(c => c.archived), active = calendars.filter(c => c.role !== "invited" && !c.archived), invitations = calendars.filter(c => c.role === "invited");
  const back = <button type="button" onClick={close} disabled={busy}><ArrowLeft size={16} />{tr("Zur Kalenderübersicht")}</button>;
  function eventRow(event: Appointment) {
    const cal = calendars.find(c => c.id === event.calendar_id);
    return <div className="li-event" key={event.id+event.start}><time>{new Date(eventDay(event) + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })} · {displayTime(event.start)}{event.start.length > 10 ? "–" + displayTime(event.end) : ""}</time><button onClick={() => editEvent(event)}>{event.title}</button><p>{cal?.title}{event.location ? " · " + event.location : ""}</p></div>;
  }
  return <div className="lcalendar" ref={editor}>
    {error && <p className="error" role="alert">{error}</p>}{notice && <p className="li-notice" role="status">{notice}</p>}
    {pane === "shares" && calendar ? <CalendarSharing calendar={calendar} close={close} />
    : pane === "calendar" ? <section className="li-editor">{back}<h2>{tr(calendar ? "Kalender bearbeiten" : "Neuer Kalender")}</h2>
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        const saved = calendar ? await api("/calendar/local/" + calendar.id, { title: calendarName, revision: calendar.revision }, "PUT") : await api("/calendar/local", { id: crypto.randomUUID(), title: calendarName });
        await refresh(); setVisible(old => [...new Set([...old, saved.id])]); close(); setNotice(tr("Kalender gespeichert."));
      }); }}>
        <label>{tr("Kalendername")}<input required maxLength={100} value={calendarName} onChange={e => setCalendarName(e.target.value)} /></label>
        <p className="muted">{tr("Der Kalender ist zunächst privat. Du kannst ihn anschliessend mit anderen Lumen-Nutzern teilen.")}</p>
        <div className="inline-actions"><button type="button" onClick={close}>{tr("Abbrechen")}</button><button className="primary" disabled={busy || !canCreate}>{tr("Kalender speichern")}</button>
          {calendar && <button type="button" onClick={() => setConfirmDelete(true)}><Trash2 size={16} />{tr("Kalender entfernen")}</button>}</div>
        {confirmDelete && calendar && <div className="li-notice"><p>{tr("Kalender und Freigaben ausblenden? Die gespeicherten Termine bleiben erhalten.")}</p><button type="button" disabled={busy} onClick={() => void run(async () => { await api("/calendar/local/" + calendar.id, { title: calendar.title, revision: calendar.revision, archived: true }, "PUT"); await refresh(); close(); })}>{tr("Kalender ausblenden")}</button></div>}
      </form></section>
    : pane === "event" && editing && calendar ? <section className="li-editor">{back}<h2>{tr(editing.revision ? "Termin bearbeiten" : "Neuer Termin")}</h2>{!writeable(calendar) && <p className="li-notice">{tr("Dieser Kalender ist nur zum Ansehen freigegeben.")}</p>}
      <form onSubmit={e => { e.preventDefault(); void run(async () => {
        const body = { id: editing.id, revision: Math.max(editing.revision, 1), title: editing.title, start: allDay ? editing.start : new Date(editing.start).toISOString(), end: allDay ? shiftDay(editing.end,1) : new Date(editing.end).toISOString(), description: editing.description, location: editing.location, source_id: editing.source_id || null, repeat:editing.repeat||"none",timezone:editing.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone,reminder_minutes:editing.reminder_minutes||0,attendees:(editing.attendees||[]).filter(Boolean) };
        await api("/calendar/local/" + calendar.id + "/events" + (editing.revision ? "/" + editing.id : ""), body, editing.revision ? "PUT" : "POST");
        setSelectedDay(editing.start.slice(0, 10)); setMonth(new Date(editing.start.slice(0, 7) + "-01T12:00")); close(); refreshEvents(); setNotice(tr("Termin gespeichert."));
      }); }}>
        {editing.repeat && editing.repeat!=="none" && <p className="li-notice">{tr("Serientermin: Änderungen gelten für die gesamte Serie.")}</p>}
        {editing.source_id && <p className="li-notice">{tr("Inhalt aus der Mail kopiert. In einem geteilten Kalender können andere diesen Text sehen.")} <a href={"/?app=inbox&mail="+editing.source_id}>{tr("Originalmail öffnen")}</a></p>}
        <fieldset disabled={busy || !writeable(calendar) || !canCreate}>
          <div className="li-fields"><label>{tr("Wiederholung")}<select value={editing.repeat||"none"} onChange={e=>setEditing({...editing,repeat:e.target.value as Appointment["repeat"]})}><option value="none">{tr("Nicht wiederholen")}</option><option value="weekly">{tr("Wöchentlich")}</option><option value="monthly">{tr("Monatlich")}</option></select></label><label>{tr("Erinnerung")}<select value={editing.reminder_minutes||0} onChange={e=>setEditing({...editing,reminder_minutes:Number(e.target.value)})}><option value="0">{tr("Keine")}</option><option value="15">{tr("15 Minuten vorher")}</option><option value="60">{tr("1 Stunde vorher")}</option><option value="1440">{tr("1 Tag vorher")}</option></select></label></div>
          <label>{tr("Teilnehmende (E-Mail-Adressen)")}<input value={(editing.attendees||[]).join(", ")} onChange={e=>setEditing({...editing,attendees:e.target.value.split(",").map(v=>v.trim())})}/></label><p className="muted">{tr("Teilnehmende werden im Termin vermerkt. Es werden keine Einladungsmails automatisch versendet.")}</p>
          <label>{tr("Titel")}<input required maxLength={200} value={editing.title} onChange={e => setEditing({ ...editing, title: e.target.value })} /></label>
          {!editing.revision && <label>{tr("Kalender")}<select value={calendar.id} onChange={e => setCalendar(calendars.find(c => c.id === e.target.value)!)}>{active.filter(writeable).map(c => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>}
          <label className="check"><input type="checkbox" checked={allDay} onChange={e => { setAllDay(e.target.checked); setEditing({ ...editing, start: e.target.checked ? editing.start.slice(0, 10) : editing.start + "T09:00", end: e.target.checked ? editing.start.slice(0,10) : editing.end + "T09:30" }); }} />{tr("Ganztägig")}</label>
          <div className="li-fields"><label>{tr("Beginn")}<input required type={allDay ? "date" : "datetime-local"} value={editing.start} onChange={e => setEditing({ ...editing, start: e.target.value })} /></label><label>{tr(allDay ? "Letzter Tag" : "Ende")}<input required type={allDay ? "date" : "datetime-local"} value={editing.end} onChange={e => setEditing({ ...editing, end: e.target.value })} /></label></div>
          <label>{tr("Ort oder Besprechungslink")}<input maxLength={500} value={editing.location} onChange={e => setEditing({ ...editing, location: e.target.value })} /></label><label>{tr("Notiz")}<textarea rows={5} maxLength={12000} value={editing.description} onChange={e => setEditing({ ...editing, description: e.target.value })} /></label>
          <div className="inline-actions"><button className="primary">{tr("Termin speichern")}</button>{editing.revision > 0 && <button type="button" onClick={() => setConfirmDelete(true)}><Trash2 size={16} />{tr("Termin löschen")}</button>}</div>
          {confirmDelete && <div className="li-notice"><p>{tr("Diesen Termin aus dem Kalender löschen?")}</p><button type="button" onClick={() => void run(async () => { await api("/calendar/local/" + calendar.id + "/events/" + editing.id + "?revision=" + editing.revision, undefined, "DELETE"); close(); refreshEvents(); setNotice(tr("Termin gelöscht.")); })}>{tr("Löschen bestätigen")}</button></div>}
        </fieldset>
      </form></section>
    : <>
      <div className="li-pagehead"><div><h2>{tr("Kalender")}</h2><p>{tr("Deine Zeit. Gemeinsam geplant.")}</p></div><button className="primary" disabled={busy || !canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={16} />{tr("Neuer Termin")}</button></div>
      <div className="li-toolbar"><div className="segmented">{(["month", "agenda", "dav"] as const).map(v => <button key={v} aria-pressed={view === v} disabled={busy || davDirty} onClick={() => setView(v)}>{tr(v === "month" ? "Monat" : v === "agenda" ? "Agenda" : "Externe Kalender")}</button>)}</div><button disabled={busy || davDirty} aria-label={tr("Kalender aktualisieren")} onClick={() => void run(async () => { await refresh(); refreshEvents(); })}><RefreshCw size={16} /></button></div>
      {view === "dav" ? <CalDAVCalendar canCreate={canCreate} onDirty={setDavDirty} /> : <>
        {!!invitations.length && <section className="li-invitations" aria-label={tr("Kalendereinladungen")}>{invitations.map(c => <div className="li-row" key={c.id}><div><strong>{c.title}</strong><p>{tr("Einladung von")} {c.owner_name} · {tr(c.invited_role==="editor"?"Gemeinsam bearbeiten":"Nur ansehen")}</p></div>{(["accept", "decline"] as const).map(action => <button key={action} disabled={busy} onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action }); await refresh(); if (action === "accept") setVisible(old => [...new Set([...old, c.id])]); })}>{tr(action === "accept" ? "Annehmen" : "Ablehnen")}</button>)}</div>)}</section>}
        <div className="li-calendar-list">{active.map(c => <div className="li-inline" key={c.id}><label className="check"><input type="checkbox" checked={visible.includes(c.id)} onChange={e => setVisible(old => e.target.checked ? [...old, c.id] : old.filter(id => id !== c.id))} />{c.title}<small>{tr(c.role === "owner" ? "Dein Kalender" : c.role === "editor" ? "Gemeinsam bearbeiten" : "Nur ansehen")}</small></label>
          {c.role === "owner" ? <><button aria-label={tr("Kalender teilen") + " · " + c.title} onClick={() => { setCalendar(c); setPane("shares"); }}><Share2 size={16} /></button><button onClick={() => editCalendar(c)}>{tr("Verwalten")}</button></> : <button onClick={() => void run(async () => { await api("/calendar/local/" + c.id + "/membership", { grant_id: c.grant_id, action: "leave" }); await refresh(); })}>{tr("Verlassen")}</button>}</div>)}
          <button disabled={busy || !canCreate} onClick={() => editCalendar()}><Plus size={16} />{tr("Kalender hinzufügen")}</button></div>
        {!!archived.length && <details className="li-notice"><summary>{tr("Ausgeblendete Kalender")}</summary>{archived.map(c=><div className="li-row" key={c.id}><strong>{c.title}</strong><button disabled={busy} onClick={()=>void run(async()=>{await api("/calendar/local/"+c.id,{title:c.title,revision:c.revision,archived:false},"PUT");await refresh();setVisible(old=>[...old,c.id]);})}>{tr("Wiederherstellen")}</button></div>)}</details>}
        {!active.length ? <div className="li-empty"><CalendarDays size={28} /><h3>{tr("Dein erster Kalender")}</h3><p>{tr("Privat beginnen und bei Bedarf einzelne Menschen einladen.")}</p><button className="primary" disabled={!canCreate || busy} onClick={() => editCalendar()}>{tr("Kalender anlegen")}</button></div>
        : <><div className="li-month-heading"><button aria-label={tr("Vorheriger Monat")} onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}><ChevronLeft size={18} /></button><h3>{month.toLocaleDateString(locale(), { month: "long", year: "numeric" })}</h3><button aria-label={tr("Nächster Monat")} onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}><ChevronRight size={18} /></button></div>
          {view === "agenda" ? events.length ? events.map(eventRow) : <p className="li-empty">{tr("Keine Termine in diesem Monat.")}</p> : <div className="li-calendar-layout"><div className="li-month-grid" aria-label={month.toLocaleDateString(locale(), { month: "long", year: "numeric" })}>
            {(weekStart==="monday"?["Mo","Di","Mi","Do","Fr","Sa","So"]:["So","Mo","Di","Mi","Do","Fr","Sa"]).map(d => <span className="li-weekday" key={d}>{tr(d)}</span>)}
            {Array.from({ length: 42 }, (_, n) => { const date = new Date(month.getFullYear(), month.getMonth(), 1 - (weekStart==="monday"?(month.getDay()+6)%7:month.getDay()) + n), key = day(date), entries = events.filter(e => overlaps(e,key)); return <button key={key} className={"li-day " + (date.getMonth() !== month.getMonth() ? "outside" : "")} aria-label={date.toLocaleDateString(locale()) + " · " + (entries.map(e => e.title).join(", ") || tr("Keine Termine"))} aria-pressed={selectedDay === key} onClick={() => setSelectedDay(key)}><span>{date.getDate()}</span>{entries.slice(0, 2).map(e => <small key={e.id+e.start}><time>{displayTime(e.start)}</time><span>{e.title}</span></small>)}{!!entries.length && <span className="li-day-count">{entries.length} ·</span>}</button>; })}
          </div><aside className="li-agenda"><h3>{new Date(selectedDay + "T12:00").toLocaleDateString(locale(), { day: "numeric", month: "long" })}</h3>{events.filter(e => overlaps(e,selectedDay)).map(eventRow)}{!events.some(e => overlaps(e,selectedDay)) && <p className="muted">{tr("Keine Termine an diesem Tag.")}</p>}<button disabled={!canCreate || !active.some(writeable)} onClick={() => editEvent()}><Plus size={16} />{tr("Termin hinzufügen")}</button><h3 className="li-next">{tr("Als Nächstes")}</h3>{events.filter(e => eventDay(e) > selectedDay).slice(0, 3).map(eventRow)}</aside></div>}</>}
      </>}
    </>}
  </div>;
}
