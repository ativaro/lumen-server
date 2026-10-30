import { useEffect,useRef,useState } from "react";
import { ArrowLeft,CalendarDays,ChevronLeft,ChevronRight,Plus,RefreshCw } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { CalendarMonth,calendarDay,calendarInput,calendarOverlaps,shiftCalendarDay } from "./calendar-month";
import { CalendarProposalReview,calendarProposalStates,type CalendarProposal } from "./calendar-proposal";

type Account={id:string;title:string};
type Collection={path:string;name:string};
type Appointment={path?:string;etag?:string;title:string;start:string;end:string;description:string;location:string;recurring?:boolean;invited?:boolean};
const display=(v:string)=>v.length===10?new Date(v+"T12:00").toLocaleDateString():new Date(v).toLocaleString();
export function CalDAVCalendar({canCreate,onDirty}:{canCreate:boolean;onDirty:(value:boolean)=>void}){
  const [accounts,setAccounts]=useState<Account[]>([]),[account,setAccount]=useState("");
  const [collections,setCollections]=useState<Collection[]>([]),[collection,setCollection]=useState("");
  const [events,setEvents]=useState<Appointment[]>([]),[selected,setSelected]=useState<Appointment|null>(null);
  const [proposals,setProposals]=useState<CalendarProposal[]>([]),[proposal,setProposal]=useState<CalendarProposal|null>(null);
  const [editing,setEditing]=useState<Appointment|null>(null),[allDay,setAllDay]=useState(false);
  const [month,setMonth]=useState(()=>new Date(new Date().getFullYear(),new Date().getMonth(),1)),[day,setDay]=useState(calendarDay(new Date()));
  const [view,setView]=useState("month"),[weekStart,setWeekStart]=useState<"monday"|"sunday">("monday");
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  const pending=useRef(false),request=useRef(crypto.randomUUID()),generation=useRef(0);
  useEffect(()=>{onDirty(!!editing);return()=>onDirty(false);},[editing,onDirty]);
  async function run(fn:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError("");try{await fn();}catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}}
  async function refresh(){
    const [a,p]=await Promise.all([api<Account[]>("/calendar/accounts"),api<CalendarProposal[]>("/calendar/proposals")]);
    setAccounts(a);setAccount(old=>a.some(v=>v.id===old)?old:a[0]?.id||"");
    setProposals(p.filter(v=>v.account_id));setProposal(old=>old?p.find(v=>v.id===old.id)||null:null);
  }
  useEffect(()=>{void run(refresh);void api("/inbox/preferences").then(p=>setWeekStart(p.week_start)).catch(e=>setError(e.message));},[]);
  useEffect(()=>{
    const c=new AbortController();setCollections([]);setCollection("");setEvents([]);setSelected(null);
    if(account)void run(async()=>{const rows=await api<Collection[]>("/calendar/accounts/"+account+"/calendars",undefined,undefined,c.signal);if(!c.signal.aborted){setCollections(rows);setCollection(rows[0]?.path||"");}});
    return()=>c.abort();
  },[account]);
  async function loadEvents(){
    if(!account||!collection){setEvents([]);return;}
    const token=++generation.current;
    const offset=weekStart==="monday"?(month.getDay()+6)%7:month.getDay();
    const start=calendarDay(new Date(month.getFullYear(),month.getMonth(),-offset)),end=calendarDay(new Date(month.getFullYear(),month.getMonth(),44-offset));
    const rows=await api<Appointment[]>("/calendar/accounts/"+account+"/events?"+new URLSearchParams({calendar:collection,start,end}));
    if(token===generation.current)setEvents(rows);
  }
  useEffect(()=>{setSelected(null);void run(loadEvents);return()=>{generation.current++;};},[account,collection,month,weekStart]);
  function edit(event?:Appointment){
    request.current=crypto.randomUUID();setProposal(null);
    setAllDay(!!event&&event.start.length===10);
    setEditing(event?{...event,start:calendarInput(event.start),end:event.end.length===10?shiftCalendarDay(event.end,-1):calendarInput(event.end)}:{title:"",start:day+"T09:00",end:day+"T09:30",description:"",location:""});
  }
  const goBack=<button disabled={busy} onClick={()=>{if(editing&&!confirm(tr("Ungespeicherte Eingaben verwerfen?")))return;setEditing(null);setSelected(null);setProposal(null);}}><ArrowLeft size={16}/>{tr("Zur Kalenderübersicht")}</button>;
  function eventRow(event:Appointment){return <div className="li-event" key={(event.path||"")+event.start}><time>{display(event.start)}</time><button disabled={busy} onClick={()=>{setSelected(event);setProposal(null);}}>{event.title||tr("Ohne Titel")}</button><p>{event.location}</p></div>;}
  return <section>
    {error&&<p className="error" role="alert">{error}</p>}{busy&&<p role="status">{tr("Kalender wird aktualisiert …")}</p>}
    {editing?<section className="li-editor">{goBack}<h2>{tr(editing.path?"Termin bearbeiten":"Neuer Termin")}</h2><form onSubmit={e=>{e.preventDefault();void run(async()=>{
      const saved=await api<CalendarProposal>("/calendar/proposals",{...editing,id:request.current,account_id:account,calendar:collection,
        start:allDay?editing.start:new Date(editing.start).toISOString(),end:allDay?shiftCalendarDay(editing.end,1):new Date(editing.end).toISOString()});
      setEditing(null);await refresh();setProposal(saved);
    });}}><fieldset disabled={busy||!canCreate}>
      <label>{tr("Titel")}<input required maxLength={500} value={editing.title} onChange={e=>setEditing({...editing,title:e.target.value})}/></label>
      <label className="check"><input type="checkbox" checked={allDay} onChange={e=>{setAllDay(e.target.checked);setEditing({...editing,start:editing.start.slice(0,10)+(e.target.checked?"":"T09:00"),end:editing.end.slice(0,10)+(e.target.checked?"":"T09:30")});}}/>{tr("Ganztägig")}</label>
      <div className="li-fields"><label>{tr("Beginn")}<input required type={allDay?"date":"datetime-local"} value={editing.start} onChange={e=>setEditing({...editing,start:e.target.value})}/></label><label>{tr("Ende")}<input required min={editing.start} type={allDay?"date":"datetime-local"} value={editing.end} onChange={e=>setEditing({...editing,end:e.target.value})}/></label></div>
      <p className="muted">{tr("Uhrzeiten werden in deiner Browser-Zeitzone eingegeben.")}</p>
      <label>{tr("Ort")}<input maxLength={500} value={editing.location} onChange={e=>setEditing({...editing,location:e.target.value})}/></label>
      <label>{tr("Beschreibung")}<textarea rows={6} maxLength={12000} value={editing.description} onChange={e=>setEditing({...editing,description:e.target.value})}/></label>
      <p className="muted">{tr("Speichern erstellt zunächst einen Vorschlag. Erst deine anschließende Freigabe ändert den Kalender.")}</p>
      <button className="primary">{tr("Änderung prüfen")}</button>
    </fieldset></form></section>:proposal?<>{goBack}<CalendarProposalReview value={proposal} canCreate={canCreate&&!busy} run={run} updated={async()=>{await refresh();await loadEvents();}}/></>:selected?<section className="li-editor">{goBack}<p className="li-eyebrow">{tr("TERMIN")}</p><h2>{selected.title}</h2><p>{display(selected.start)} – {display(selected.end)}</p><p>{selected.location}</p><div className="inbox-body">{selected.description}</div>
      {selected.recurring||selected.invited?<p className="li-notice">{tr("Serien und Einladungen bitte im ursprünglichen Kalender bearbeiten.")}</p>:<button disabled={busy||!canCreate||!selected.etag} onClick={()=>edit(selected)}>{tr("Bearbeiten")}</button>}
    </section>:<>
      <div className="li-calendar-list"><label>{tr("Kalenderkonto")}<select value={account} disabled={busy} onChange={e=>setAccount(e.target.value)}><option value="">{tr("Konto auswählen")}</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.title}</option>)}</select></label><label>{tr("Kalender")}<select value={collection} disabled={busy} onChange={e=>setCollection(e.target.value)}><option value="">{tr("Kalender auswählen")}</option>{collections.map(c=><option key={c.path} value={c.path}>{c.name}</option>)}</select></label>
      <button disabled={busy||!collection||!canCreate} onClick={()=>edit()}><Plus size={16}/>{tr("Neuer Termin")}</button><button disabled={busy} onClick={()=>void run(async()=>{await refresh();await loadEvents();})}><RefreshCw size={16}/>{tr("Aktualisieren")}</button></div>
      {!accounts.length?<p className="li-empty"><CalendarDays size={24}/>{tr("Verbinde ein CalDAV-Konto im Bereich Konten.")}</p>:<>
      <div className="li-month-heading"><button disabled={busy} aria-label={tr("Vorheriger Monat")} onClick={()=>setMonth(new Date(month.getFullYear(),month.getMonth()-1,1))}><ChevronLeft size={18}/></button><h3>{month.toLocaleDateString(undefined,{month:"long",year:"numeric"})}</h3><button disabled={busy} aria-label={tr("Nächster Monat")} onClick={()=>setMonth(new Date(month.getFullYear(),month.getMonth()+1,1))}><ChevronRight size={18}/></button></div>
      <div className="inline-actions"><button aria-pressed={view==="month"} onClick={()=>setView("month")}>{tr("Monat")}</button><button aria-pressed={view==="agenda"} onClick={()=>setView("agenda")}>{tr("Agenda")}</button></div>
      {view==="agenda"?events.length?events.map(eventRow):<p className="li-empty">{tr("Keine Termine in diesem Monat.")}</p>:<div className="li-calendar-layout"><CalendarMonth events={events} month={month} selected={day} onSelect={(key,keyboard)=>{setDay(key);if(keyboard)setMonth(new Date(key.slice(0,7)+"-01T12:00"));}} weekStart={weekStart}/><aside className="li-agenda"><h3>{display(day)}</h3>{events.filter(e=>calendarOverlaps(e,day)).map(eventRow)}{!events.some(e=>calendarOverlaps(e,day))&&<p className="muted">{tr("Keine Termine an diesem Tag.")}</p>}</aside></div>}
      </>}
      {!!proposals.length&&<details className="li-form-section"><summary>{tr("Terminänderungen prüfen")} · {proposals.filter(p=>p.state==="pending").length}</summary>{proposals.map(p=><button className="li-draft-row" key={p.id} onClick={()=>setProposal(p)}><span>{p.after.title}</span><small>{tr(calendarProposalStates[p.state]||p.state)}</small></button>)}</details>}
    </>}
  </section>;
}
