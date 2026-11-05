import { useEffect, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type {Overview} from './projects';
import "./project-watch.css";
import {WatchStatus,type WatchTiming} from "./watch-status";
import {WatchPreparation,type Preparation} from "./watch-preparation";
import {WatchExternalSources,type ExternalSource} from "./project-watch-sources";

type Source = { id: string; title: string; ai_allowed?: boolean; kind?: "note" | "project_task" | "file" };
type Routine = WatchTiming & { id: string; revision: number; enabled: boolean; source_ids: (string|ExternalSource)[];
  preparation?:Preparation; prompt: string; interval_minutes:number; timezone: string; quiet_start: number; quiet_end: number; project_error: string };
type WatchState = { routine: Routine | null; latest: { state: string; error: string | null } | null };
type Suggestion = { routine_id: string; key: string; title: string; detail: string; next_step: string;
  revision: number; feedback: string; snoozed_until: string | null;
  evidence: { id: string; kind?: "note" | "project_task" | "file" | "inbox" | "calendar" | "mcp" | "inbox_task"; connection_id?:string; revision: number; quote: string }[] };

export function ProjectAttention({projectId, disabled, onDirty, openNote, openProjectTask, openFile, openExternal, createdTask, plan}: {
  projectId:string;disabled:boolean;onDirty:(value:boolean)=>void;createdTask:(id:string)=>void;
  openNote:(id:string)=>void;openProjectTask:(id:string)=>void;openFile:(id:string)=>void;openExternal?:(kind:"inbox"|"calendar"|"inbox_task",id:string)=>void;
  plan?:(text:string)=>void;
}) {
  const [data,setData]=useState<Overview|null>(null),[goal,setGoal]=useState('');
  const [editingGoal,setEditingGoal]=useState(false);
  const [suggestionDirty,setSuggestionDirty]=useState(false);
  const [watchDirty,setWatchDirty]=useState(false),[saving,setSaving]=useState(false),[error,setError]=useState('');
  const [refresh,setRefresh]=useState(0);
  const goalDirty=!!data&&goal!==data.project.goal;
  useEffect(()=>{onDirty(goalDirty||watchDirty||suggestionDirty||saving);return()=>onDirty(false);},[goalDirty,watchDirty,suggestionDirty,saving,onDirty]);
  useEffect(()=>{
    const controller=new AbortController();
    api<Overview>('/projects/'+projectId,undefined,undefined,controller.signal).then(value=>{
      if(!controller.signal.aborted){setData(value);setGoal(value.project.goal);setError('');}
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[projectId,refresh]);
  async function saveGoal(){
    if(!data)return;setSaving(true);setError('');
    try{
      const current=data.project;
      const saved=await api<Overview['project']>(`/projects/${projectId}/items/${projectId}`,{
        revision:current.revision,title:current.title,notes:current.notes,goal,
        attachments:current.attachments,depends:current.depends,done:current.done,due:current.due,
      },'PUT');
      setData({...data,project:saved});setGoal(saved.goal);setEditingGoal(false);
    }catch(e){setError((e as Error).message);}finally{setSaving(false);}
  }
  return <section className="project-attention">
    {error&&<p role="alert" className="error">{error}<button onClick={()=>setRefresh(value=>value+1)} disabled={goalDirty||watchDirty||suggestionDirty||saving}>{tr('Neu laden')}</button></p>}
    {!data?<p role="status">{tr('Wird geladen …')}</p>:<>
      {!data.project.goal.trim()||editingGoal?<label>{tr('Projektziel')}<textarea rows={3} maxLength={8000} value={goal} disabled={disabled||saving||watchDirty||suggestionDirty} onChange={e=>setGoal(e.target.value)}/></label>:<div className="watch-project-goal"><span className="eyebrow">{tr('Projektziel')}</span><p>{goal}</p><button className="text-button" disabled={disabled||saving||watchDirty||suggestionDirty} onClick={()=>setEditingGoal(true)}>{tr('Projektziel ändern')}</button></div>}
      {goalDirty&&<button className="primary" disabled={disabled||saving||!goal.trim()} onClick={()=>void saveGoal()}>{tr('Projektziel speichern')}</button>}
      <ProjectWatch projectId={projectId} projectRevision={data.project.revision} goal={data.project.goal}
        notes={data.notes} files={data.files} tasks={data.items.filter(item=>item.kind==='manual'&&!item.archived&&!data.items.some(parent=>parent.id===item.parent_id&&parent.archived))}
        disabled={disabled||saving||goalDirty||suggestionDirty} onDirty={setWatchDirty} plan={plan}/>
      <ProjectSuggestions projectId={projectId} disabled={disabled||saving||goalDirty||watchDirty} onDirty={setSuggestionDirty} createdTask={createdTask} openNote={openNote} openProjectTask={openProjectTask} openFile={openFile} openExternal={openExternal}/>
    </>}
  </section>;
}

export function ProjectWatch({ projectId, projectRevision, goal, notes, tasks, files, disabled, onDirty, plan }: {
  projectId: string; projectRevision: number; goal: string; notes: Source[]; files: Overview['files']; tasks: {id: string; title: string}[]; disabled: boolean;
  onDirty: (dirty: boolean) => void;
  plan?:(text:string)=>void;
}) {
  const [state, setState] = useState<WatchState | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [external,setExternal]=useState<ExternalSource[]>([]);
  const sources: Source[] = [...notes.map(n => ({...n, kind: "note" as const})), ...tasks.map(t => ({...t, kind: "project_task" as const, ai_allowed: true})), ...files.map(f=>({id:f.anchor_id,title:f.name,kind:'file' as const,ai_allowed:true}))];
  const [prompt, setPrompt] = useState("");
  const [preparation,setPreparation]=useState<Preparation>({});
  const [quiet, setQuiet] = useState([22, 7]);
  const [interval,setIntervalMinutes]=useState(15);
  const [zone, setZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Zurich");
  const [busy, setBusy] = useState(false), [dirty, setDirty] = useState(false), [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [reviewed,setReviewed]=useState(false);
  useEffect(()=>setReviewed(false),[selected,external,prompt,quiet,interval,zone,preparation]);
  useEffect(() => { onDirty(dirty || busy); return () => onDirty(false); }, [dirty, busy, onDirty]);
  useEffect(() => {
    const controller = new AbortController();
    api<WatchState>(`/projects/${projectId}/watch`, undefined, undefined, controller.signal).then(async value => {
      if (controller.signal.aborted) return;
      setPrompt(value.routine?.prompt || goal);setPreparation(value.routine?.preparation||{});
      setState(value); setSelected((value.routine?.source_ids || []).filter((s):s is string=>typeof s==="string")); setExternal((value.routine?.source_ids || []).filter((s):s is ExternalSource=>typeof s!=="string")); setDirty(false); setError("");
      if (value.routine) { setIntervalMinutes(value.routine.interval_minutes||15); setQuiet([value.routine.quiet_start, value.routine.quiet_end]); setZone(value.routine.timezone); }
      const proposal=new URLSearchParams(location.search).get('watch_proposal');
      if(proposal&&/^[0-9a-f-]{36}$/i.test(proposal)){
        const draft=await api<{configuration:Routine}>(`/projects/${projectId}/watch/proposals/${proposal}`,undefined,undefined,controller.signal);
        if(controller.signal.aborted)return;
        const config=draft.configuration;
        setPrompt(config.prompt);setPreparation(config.preparation||{});setSelected(config.source_ids.filter((source):source is string=>typeof source==='string'));
        setExternal(config.source_ids.filter((source):source is ExternalSource=>typeof source!=='string'));
        setIntervalMinutes(config.interval_minutes||15);setQuiet([config.quiet_start,config.quiet_end]);setZone(config.timezone);setDirty(true);
      }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [projectId, reload]);
  async function save(enabled: boolean) {
    setBusy(true); setError("");
    try {
      const routine = await api<Routine>(`/projects/${projectId}/watch`, {
        revision: state?.routine?.revision || 0, project_revision: projectRevision, enabled,
        source_ids: [...selected,...external], prompt, preparation, interval_minutes:interval, timezone: zone, quiet_start: quiet[0], quiet_end: quiet[1],
      }, "PUT");
      setState({routine, latest: null}); setDirty(false);
      const url=new URL(location.href);url.searchParams.delete('watch_proposal');history.replaceState(null,'',url);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="project-watch" aria-label={tr("Lumen Mitdenken")}>
    <h3>{tr("Lumen Mitdenken")}</h3>
    <p>{tr("Sag Lumen, worauf es achten soll. Es prüft passende Änderungen und übernimmt ausdrücklich gewählte Vorbereitungen.")}</p>
    <p role="status">{tr(!state ? "Wird geladen …" : state.routine?.enabled ? "Mitdenken ist aktiv" : "Mitdenken ist pausiert")}</p>
    {error && <p className="error" role="alert">{error} <button disabled={busy} onClick={() => {
      if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setReload(v => v + 1);
    }}>{tr("Neu laden")}</button></p>}
    {state?.routine&&<WatchStatus value={state.routine} compact/>}
    {state?.routine?.project_error && <p role="alert" className="error">{tr(state.routine.project_error)}</p>}
    {state?.latest?.error && <p role="status">{tr(state.latest.error)}</p>}
    {!goal.trim() && <p>{tr("Speichere zuerst ein Projektziel.")}</p>}
    <fieldset disabled={disabled || busy || !state}>
      <legend>{tr('Beobachtung einrichten')}</legend>
      <label>{tr("Worauf soll Lumen achten?")}<textarea value={prompt} maxLength={4000} rows={3}
        onChange={e => { setPrompt(e.target.value); setDirty(true); }} /></label>
      {plan&&<button className="secondary" disabled={!prompt.trim()||!goal.trim()} onClick={()=>plan(`Plane eine Beobachtung für dieses Projekt. Mein Ziel: ${prompt}\n${selected.length||external.length?'Diese Quellen habe ich gewählt: '+JSON.stringify([...selected,...external]):'Schlage passende Quellen aus diesem Projekt vor.'}\nBerücksichtige das gespeicherte Projektziel und die aktuelle Beobachtung. Gib mir einen Vorschlag mit Link zum Prüfen. Aktiviere nichts und ändere keine Quellen.`)}>{tr("Mit Lumen planen")}</button>}
      <h4>{tr("Diese Quellen und künftige Fassungen beobachten")}</h4>
      {!sources.some(n => n.ai_allowed) && !external.length && <p>{tr("Füge Projektquellen hinzu oder wähle unten Inbox, Kalender oder einen Dienst.")}</p>}
      <div className="watch-sources">{sources.map(note => <label key={note.id} className="watch-check">
        <input type="checkbox" checked={selected.includes(note.id)} disabled={!note.ai_allowed}
          onChange={e => { setSelected(ids => e.target.checked ? [...ids, note.id] : ids.filter(id => id !== note.id)); setDirty(true); }} />
        <span>{note.title} · {tr(note.kind === "project_task" ? "Aufgabe" : note.kind === 'file' ? 'Datei' : "Notiz")}{!note.ai_allowed && ` · ${tr("Nicht für KI freigegeben")}`}</span>
      </label>)}</div>
      {selected.some(id => !sources.some(note => note.id === id && note.ai_allowed)) &&
        <p role="alert">{tr("Eine gewählte Quelle ist nicht mehr verfügbar. Auswahl bereinigen.")} <button type="button"
          onClick={() => { setSelected(ids => ids.filter(id => sources.some(n => n.id === id && n.ai_allowed))); setDirty(true); }}>{tr("Auswahl bereinigen")}</button></p>}
      <WatchExternalSources projectId={projectId} value={external} change={value=>{setExternal(value);setDirty(true);}}/>
      <WatchPreparation value={preparation} change={value=>{setPreparation(value);setDirty(true)}} hasMail={external.some(source=>source.kind==='inbox')}/>
      <details className="watch-timing"><summary>{tr('Zeitpunkt und Ruhezeiten')}</summary>
      <div className="watch-clock">
        <label>{tr("Prüfintervall in Minuten")}<input type="number" min={15} max={525600} value={interval} onChange={e=>{setIntervalMinutes(Number(e.target.value));setDirty(true);}}/></label>
        <label>{tr("Ruhezeit ab")}<input type="number" min={0} max={23} value={quiet[0]} onChange={e => { setQuiet([Number(e.target.value), quiet[1]]); setDirty(true); }} /></label>
        <label>{tr("Ruhezeit bis")}<input type="number" min={0} max={23} value={quiet[1]} onChange={e => { setQuiet([quiet[0], Number(e.target.value)]); setDirty(true); }} /></label>
        <label>{tr("Zeitzone")}<input value={zone} maxLength={80} onChange={e => { setZone(e.target.value); setDirty(true); }} /></label>
      </div>
      <small>{tr("Gleiche Stunden schalten die Ruhezeit aus. Höchstens 24 automatische Läufe pro Tag über alle Routinen.")}</small>
      </details>
      {reviewed&&<section className="watch-review" aria-label={tr('Beobachtung prüfen')}><h4>{tr('So bleibt Lumen für dich dran')}</h4><p>{prompt}</p><p className="muted">{tr('Gewählte Quellen')}: {selected.map(id=>sources.find(source=>source.id===id)?.title||tr('Nicht verfügbar')).join(', ')}{external.length>0&&` · ${external.length} ${tr('weitere Quellen')}`}</p><p className="muted">{tr('Prüft Änderungen und bereitet Hinweise vor. Es werden keine Mails versendet oder Termine geändert.')}</p></section>}
      <div className="watch-actions">
        <button className="primary" disabled={!goal.trim() || !prompt.trim() || !Number.isInteger(interval) || interval<15 || interval>525600 || !selected.length && !external.length || selected.length+external.length > 20 || selected.some(id => !sources.some(n => n.id === id && n.ai_allowed))}
          onClick={() => reviewed ? save(true) : setReviewed(true)}>{tr(reviewed ? state?.routine?.enabled ? "Auswahl speichern und erneut prüfen" : "Mitdenken aktivieren" : "Auswahl prüfen")}</button>
        {state?.routine?.enabled && <button className="secondary" onClick={() => save(false)}>{tr("Mitdenken pausieren")}</button>}
        <button className="text-button" onClick={() => { if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setReload(v => v + 1); }}>{tr("Prüfstatus aktualisieren")}</button>
      </div>
    </fieldset>
  </section>;
}

export function ProjectSuggestions({ projectId, openNote, openProjectTask, openFile, openExternal, configure, disabled, onDirty, createdTask }: {
  disabled:boolean;onDirty:(dirty:boolean)=>void;createdTask:(id:string)=>void;
  projectId: string; openNote: (id: string) => void; openProjectTask: (id: string) => void; openFile:(id:string)=>void; openExternal?:(kind:"inbox"|"calendar"|"inbox_task",id:string)=>void; configure?: () => void;
}) {
  const [items, setItems] = useState<Suggestion[]>([]), [busy, setBusy] = useState(false);
  const [draft,setDraft]=useState<{item:Suggestion;title:string;notes:string}|null>(null);
  useEffect(()=>{onDirty(!!draft||busy);return()=>onDirty(false);},[draft,busy,onDirty]);
  const [error, setError] = useState(""), [loaded, setLoaded] = useState(false), [history, setHistory] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); let running = false;
    async function load() {
      if (running) return; running = true;
      try {
        const result = await api<Suggestion[]>(`/projects/${projectId}/suggestions`, undefined, undefined, controller.signal);
        if (!controller.signal.aborted) { setItems(result); setLoaded(true); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { running = false; }
    }
    void load(); const timer = setInterval(load, 15000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [projectId, refresh]);
  async function respond(item: Suggestion, feedback: string) {
    setBusy(true); setError("");
    try {
      const result = await api<Partial<Suggestion>>(`/projects/${projectId}/suggestions/${item.routine_id}`, {
        key: item.key, revision: item.revision, feedback,
      });
      setItems(rows => rows.map(row => row.key === item.key ? {...row, ...result} : row));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(v => v + 1); }
  }
  async function createTask() {
    if(!draft||busy)return;setBusy(true);setError("");
    try {
      const result=await api<{id:string}>(`/projects/${projectId}/suggestions/${draft.item.routine_id}/task`, {
        key:draft.item.key,revision:draft.item.revision,title:draft.title,notes:draft.notes,
      });
      setDraft(null);createdTask(result.id);
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  const shown = items.filter(item => history || item.feedback === "open" && (!item.snoozed_until || Date.parse(item.snoozed_until) <= Date.now()));
  return <section className="project-suggestions panel" aria-label={tr("Lumen Heute")}>
    <div className="watch-heading"><h2>{tr("Lumen Heute")}</h2>{configure && <button className="text-button" onClick={configure}>{tr("Im Projekt einrichten")}</button>}</div>
    <p className="muted">{tr("Belegte nächste Schritte für dieses Projekt.")}</p>
    {error && <p role="alert" className="error">{error} <button onClick={() => { setError(""); setRefresh(v => v + 1); }}>{tr("Erneut laden")}</button></p>}
    <label className="watch-check"><input type="checkbox" checked={history} onChange={e => setHistory(e.target.checked)} />{tr("Zurückgestellte und bewertete Vorschläge zeigen")}</label>
    {!shown.length && <p role="status">{tr(loaded ? "Gerade liegt kein aktueller Vorschlag vor." : "Wird geladen …")}</p>}
    <div className="watch-cards">{shown.map(item => <article key={item.key} className="watch-card">
      <h3>{item.title}</h3><strong>{tr("Warum jetzt?")}</strong><p>{item.detail}</p>
      {item.next_step&&<><strong>{tr("Nächster Schritt")}</strong><p>{item.next_step}</p></>}
      <details><summary>{tr("Quellenbelege")}</summary>{item.evidence.map((source, i) => <blockquote key={i}>
        <p>{source.quote}</p>{source.kind==="mcp"?<a href={"?app=settings&section=connections&connection="+source.connection_id}>{tr("Dienstverbindung ansehen")}</a>:<button className="text-button" onClick={() => source.kind === "inbox" || source.kind === "calendar" || source.kind === "inbox_task" ? openExternal?.(source.kind,source.id) : source.kind === "project_task" ? openProjectTask(source.id) : source.kind === 'file' ? openFile(source.id) : openNote(source.id)}>{tr(source.kind === "inbox" ? "Nachricht öffnen" : source.kind === "calendar" ? "Kalender öffnen" : ["project_task","inbox_task"].includes(source.kind||"") ? "Aufgabe öffnen" : source.kind === 'file' ? 'Datei öffnen' : "Notiz öffnen")}{!["inbox","calendar","inbox_task"].includes(source.kind||"")&&<> · {tr("Fassung")} {source.revision}</>}</button>}
      </blockquote>)}</details>
      {item.feedback !== "open" && <p>{tr(item.feedback === "done" ? "Als erledigt markiert" : "Als nicht relevant markiert")}</p>}
      {item.snoozed_until && <p>{tr("Zurückgestellt bis")} {new Date(item.snoozed_until).toLocaleString(locale())}</p>}
      {draft?.item.key===item.key?<form className="watch-task-review" onSubmit={e=>{e.preventDefault();void createTask();}}>
        <h4>{tr("Aufgabe prüfen")}</h4>
        <p>{tr("Die Aufgabe gehört zum Projekt. Projektmitglieder können diesen Text sehen. Originalquellen behalten ihre Freigaben.")}</p>
        <label>{tr("Titel")}<input maxLength={160} value={draft.title} disabled={busy} onChange={e=>setDraft({...draft,title:e.target.value})}/></label>
        <label>{tr("Aufgabentext")}<textarea maxLength={12000} rows={5} value={draft.notes} disabled={busy} onChange={e=>setDraft({...draft,notes:e.target.value})}/></label>
        <p className="muted">{tr("Danach kannst du eine Erinnerung oder eine vorhandene Code-Aktion wählen. Es startet nichts automatisch.")}</p>
        <div className="watch-actions"><button className="primary" disabled={busy||disabled||!draft.title.trim()}>{tr("Übernehmen und öffnen")}</button>
        <button type="button" disabled={busy} onClick={()=>setDraft(null)}>{tr("Verwerfen")}</button></div>
      </form>:<button className="secondary" disabled={busy||disabled||!!draft} onClick={()=>setDraft({item,title:item.title.slice(0,160),notes:item.detail+"\n\n"+item.next_step})}>{tr("Als Aufgabe planen")}</button>}
      <div className="watch-actions">
        {item.feedback === "open" && !item.snoozed_until ? <>
          <button className="primary" disabled={busy||disabled||!!draft} onClick={() => respond(item, "done")}>{tr("Erledigt")}</button>
          <button className="secondary" disabled={busy||disabled||!!draft} onClick={() => respond(item, "later")}>{tr("In einer Stunde")}</button>
          <button className="text-button" disabled={busy||disabled||!!draft} onClick={() => respond(item, "dismissed")}>{tr("Nicht relevant")}</button>
        </> : <button disabled={busy||disabled||!!draft} onClick={() => respond(item, "open")}>{tr("Wieder öffnen")}</button>}
      </div>
    </article>)}</div>
  </section>;
}
