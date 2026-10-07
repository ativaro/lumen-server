import { useEffect, useState } from "react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import "./project-watch.css";

type Note = { id: string; title: string; ai_allowed?: boolean };
type Routine = { id: string; revision: number; enabled: boolean; source_ids: string[];
  timezone: string; quiet_start: number; quiet_end: number; project_error: string };
type WatchState = { routine: Routine | null; latest: { state: string; error: string | null } | null };
type Suggestion = { routine_id: string; key: string; title: string; detail: string; next_step: string;
  revision: number; feedback: string; snoozed_until: string | null;
  evidence: { id: string; revision: number; quote: string }[] };

export function ProjectWatch({ workspace, projectRevision, goal, notes, disabled, onDirty }: {
  workspace: string; projectRevision: number; goal: string; notes: Note[]; disabled: boolean;
  onDirty: (dirty: boolean) => void;
}) {
  const [state, setState] = useState<WatchState | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [quiet, setQuiet] = useState([22, 7]);
  const [zone, setZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Zurich");
  const [busy, setBusy] = useState(false), [dirty, setDirty] = useState(false), [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => { onDirty(dirty || busy); return () => onDirty(false); }, [dirty, busy, onDirty]);
  useEffect(() => {
    const controller = new AbortController();
    api<WatchState>(`/projects/${workspace}/watch`, undefined, undefined, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      setState(value); setSelected(value.routine?.source_ids || []); setDirty(false); setError("");
      if (value.routine) { setQuiet([value.routine.quiet_start, value.routine.quiet_end]); setZone(value.routine.timezone); }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [workspace, reload]);
  async function save(enabled: boolean) {
    setBusy(true); setError("");
    try {
      const routine = await api<Routine>(`/projects/${workspace}/watch`, {
        revision: state?.routine?.revision || 0, project_revision: projectRevision, enabled,
        source_ids: selected, timezone: zone, quiet_start: quiet[0], quiet_end: quiet[1],
      }, "PUT");
      setState({routine, latest: null}); setDirty(false);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="project-watch" aria-label={tr("Lumen Mitdenken")}>
    <h3>{tr("Lumen Mitdenken")}</h3>
    <p>{tr("Lumen prüft Änderungen dieser Notizen und deines Projektplans gegen dein gespeichertes Ziel. Vorschläge führen keine Änderungen aus.")}</p>
    <p role="status">{tr(!state ? "Wird geladen …" : state.routine?.enabled ? "Mitdenken ist aktiv" : "Mitdenken ist pausiert")}</p>
    {error && <p className="error" role="alert">{error} <button disabled={busy} onClick={() => {
      if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setReload(v => v + 1);
    }}>{tr("Neu laden")}</button></p>}
    {state?.routine?.project_error && <p role="alert" className="error">{tr(state.routine.project_error)}</p>}
    {state?.latest?.error && <p role="status">{tr(state.latest.error)}</p>}
    {!goal.trim() && <p>{tr("Speichere zuerst ein Projektziel unter Notizen.")}</p>}
    <fieldset disabled={disabled || busy || !state}>
      <legend>{tr("Diese Notizen und künftige Fassungen beobachten")}</legend>
      {!notes.some(n => n.ai_allowed) && <p>{tr("Gib zuerst die gewünschten Notizen in Lumen Wissen für die KI frei.")}</p>}
      <div className="watch-sources">{notes.map(note => <label key={note.id} className="watch-check">
        <input type="checkbox" checked={selected.includes(note.id)} disabled={!note.ai_allowed}
          onChange={e => { setSelected(ids => e.target.checked ? [...ids, note.id] : ids.filter(id => id !== note.id)); setDirty(true); }} />
        <span>{note.title}{!note.ai_allowed && ` · ${tr("Nicht für KI freigegeben")}`}</span>
      </label>)}</div>
      {selected.some(id => !notes.some(note => note.id === id && note.ai_allowed)) &&
        <p role="alert">{tr("Eine gewählte Quelle ist nicht mehr verfügbar. Auswahl bereinigen.")} <button type="button"
          onClick={() => { setSelected(ids => ids.filter(id => notes.some(n => n.id === id && n.ai_allowed))); setDirty(true); }}>{tr("Auswahl bereinigen")}</button></p>}
      <div className="watch-clock">
        <label>{tr("Ruhezeit ab")}<input type="number" min={0} max={23} value={quiet[0]} onChange={e => { setQuiet([Number(e.target.value), quiet[1]]); setDirty(true); }} /></label>
        <label>{tr("Ruhezeit bis")}<input type="number" min={0} max={23} value={quiet[1]} onChange={e => { setQuiet([quiet[0], Number(e.target.value)]); setDirty(true); }} /></label>
        <label>{tr("Zeitzone")}<input value={zone} maxLength={80} onChange={e => { setZone(e.target.value); setDirty(true); }} /></label>
      </div>
      <small>{tr("Gleiche Stunden schalten die Ruhezeit aus. Höchstens 24 automatische Läufe pro Tag über alle Routinen.")}</small>
      <div className="watch-actions">
        <button disabled={!goal.trim() || !selected.length || selected.length > 20 || selected.some(id => !notes.some(n => n.id === id && n.ai_allowed))}
          onClick={() => save(true)}>{tr(state?.routine?.enabled ? "Auswahl speichern und erneut prüfen" : "Mitdenken aktivieren")}</button>
        {state?.routine?.enabled && <button className="secondary" onClick={() => save(false)}>{tr("Mitdenken pausieren")}</button>}
        <button className="text-button" onClick={() => { if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setReload(v => v + 1); }}>{tr("Prüfstatus aktualisieren")}</button>
      </div>
    </fieldset>
  </section>;
}

export function ProjectSuggestions({ workspace, openNote, configure }: {
  workspace: string; openNote: (id: string) => void; configure?: () => void;
}) {
  const [items, setItems] = useState<Suggestion[]>([]), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [loaded, setLoaded] = useState(false), [history, setHistory] = useState(false);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); let running = false;
    async function load() {
      if (running) return; running = true;
      try {
        const result = await api<Suggestion[]>(`/projects/${workspace}/suggestions`, undefined, undefined, controller.signal);
        if (!controller.signal.aborted) { setItems(result); setLoaded(true); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { running = false; }
    }
    void load(); const timer = setInterval(load, 15000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [workspace, refresh]);
  async function respond(item: Suggestion, feedback: string) {
    setBusy(true); setError("");
    try {
      const result = await api<Partial<Suggestion>>(`/projects/${workspace}/suggestions/${item.routine_id}`, {
        key: item.key, revision: item.revision, feedback,
      });
      setItems(rows => rows.map(row => row.key === item.key ? {...row, ...result} : row));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(v => v + 1); }
  }
  const shown = items.filter(item => history || item.feedback === "open" && (!item.snoozed_until || Date.parse(item.snoozed_until) <= Date.now()));
  return <section className="project-suggestions panel" aria-label={tr("Lumen Heute")}>
    <div className="watch-heading"><h2>{tr("Lumen Heute")}</h2>{configure && <button className="text-button" onClick={configure}>{tr("Im Projekt einrichten")}</button>}</div>
    <p className="muted">{tr("Belegte nächste Schritte für den gewählten Projektarbeitsraum.")}</p>
    {error && <p role="alert" className="error">{error} <button onClick={() => { setError(""); setRefresh(v => v + 1); }}>{tr("Erneut laden")}</button></p>}
    <label className="watch-check"><input type="checkbox" checked={history} onChange={e => setHistory(e.target.checked)} />{tr("Zurückgestellte und bewertete Vorschläge zeigen")}</label>
    {!shown.length && <p role="status">{tr(loaded ? "Gerade liegt kein aktueller Vorschlag vor." : "Wird geladen …")}</p>}
    <div className="watch-cards">{shown.map(item => <article key={item.key} className="watch-card">
      <h3>{item.title}</h3><strong>{tr("Warum jetzt?")}</strong><p>{item.detail}</p>
      <strong>{tr("Nächster Schritt")}</strong><p>{item.next_step}</p>
      <details><summary>{tr("Quellenbelege")}</summary>{item.evidence.map((source, i) => <blockquote key={i}>
        <p>{source.quote}</p><button className="text-button" onClick={() => openNote(source.id)}>{tr("Notiz öffnen")} · {tr("Fassung")} {source.revision}</button>
      </blockquote>)}</details>
      {item.feedback !== "open" && <p>{tr(item.feedback === "done" ? "Als erledigt markiert" : "Als nicht relevant markiert")}</p>}
      {item.snoozed_until && <p>{tr("Zurückgestellt bis")} {new Date(item.snoozed_until).toLocaleString(locale())}</p>}
      <div className="watch-actions">
        {item.feedback === "open" && !item.snoozed_until ? <>
          <button disabled={busy} onClick={() => respond(item, "done")}>{tr("Erledigt")}</button>
          <button className="secondary" disabled={busy} onClick={() => respond(item, "later")}>{tr("In einer Stunde")}</button>
          <button className="text-button" disabled={busy} onClick={() => respond(item, "dismissed")}>{tr("Nicht relevant")}</button>
        </> : <button disabled={busy} onClick={() => respond(item, "open")}>{tr("Wieder öffnen")}</button>}
      </div>
    </article>)}</div>
  </section>;
}
