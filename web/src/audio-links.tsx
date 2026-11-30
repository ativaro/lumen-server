import { useEffect, useRef, useState } from "react";
import { FileText, FolderKanban, X } from "lucide-react";
import { api, type Task } from "./api";
import { tr } from "./i18n";

type Linked = { notes: { id: string; title: string }[]; projects: { id: string; title: string; revision: number }[] };
type Project = { id: string; title: string; revision: number; role: string; archived: boolean };
type Record = { id: string; title: string; revision: number; recording: string | null };
const ended = (task: Task) => ["completed", "failed", "cancelled", "interrupted"].includes(task.state);

/** A recording with text as a note in Lumen Notes and as material of a project; both stay linked here. */
export function AudioLinks({ record, summary, summarize, disabled }: {
  record: Record;
  /** A finished summary on screen: the note can take it instead of asking Lumen again. */
  summary?: Task;
  /** Starts Lumen's summary of the recording's text. */
  summarize: () => Promise<Task>;
  disabled: boolean;
}) {
  const [linked, setLinked] = useState<Linked | null>(null), [reload, setReload] = useState(0);
  const [dialog, setDialog] = useState<"note" | "projects" | null>(null), [projects, setProjects] = useState<Project[]>([]);
  const [mode, setMode] = useState<"text" | "summary">("text"), [marks, setMarks] = useState(true);
  const [collection, setCollection] = useState(""), [collections, setCollections] = useState<string[]>([]), [project, setProject] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [done, setDone] = useState<{ id: string; title: string } | null>(null);
  const [writing, setWriting] = useState<Task | null>(null);
  const request = useRef(""), ref = useRef<HTMLDialogElement>(null), job = useRef<{ marks: boolean; collection: string; project: string } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<Linked>("/media/records/" + record.id + "/links", undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setLinked(value); })
      .catch(() => { if (!controller.signal.aborted) setLinked(null); });
    return () => controller.abort();
  }, [record.id, record.revision, reload]);
  useEffect(() => {
    if (!dialog) return;
    const opener = document.activeElement, element = ref.current;
    element?.showModal();
    const controller = new AbortController();
    Promise.all([
      api<{ items: Project[] }>("/project-collections?query=", undefined, undefined, controller.signal),
      dialog === "note" ? api<{ name: string }[]>("/note-collections", undefined, undefined, controller.signal) : Promise.resolve([]),
    ]).then(([page, rows]) => {
      if (controller.signal.aborted) return;
      setProjects(page.items.filter(value => !value.archived && value.role !== "reader"));
      setCollections(rows.map(row => row.name).filter(Boolean));
    }).catch(failure => { if (!controller.signal.aborted) setError((failure as Error).message); });
    return () => { controller.abort(); element?.close(); if (opener instanceof HTMLElement && opener.isConnected) opener.focus(); };
  }, [dialog]);
  // Lumen's summary runs on the server; once it is there the note is made from it.
  useEffect(() => {
    if (!writing || ended(writing)) return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      api<Task>("/tasks/" + writing.id, undefined, undefined, controller.signal)
        .then(value => { if (!controller.signal.aborted) setWriting(value); })
        .catch(failure => { if (!controller.signal.aborted) setError((failure as Error).message); });
    }, 2000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [writing?.id, writing?.state]);
  useEffect(() => {
    if (!writing || !ended(writing) || !job.current) return;
    const chosen = job.current; job.current = null;
    if (writing.state === "completed") void run(() => create(writing.id, chosen));
    else setError(tr(writing.error || "Lumen konnte die Zusammenfassung nicht schreiben."));
  }, [writing]);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError("");
    try { await action(); } catch (failure) { setError((failure as Error).message); } finally { setBusy(false); }
  }
  async function create(summaryTask: string | null, chosen: { marks: boolean; collection: string; project: string }) {
    const signature = JSON.stringify([record.id, record.revision, summaryTask, chosen]);
    if (!request.current.startsWith(signature + " ")) request.current = signature + " " + crypto.randomUUID();
    const note = await api<{ id: string; title: string }>("/media/records/" + record.id + "/note", {
      revision: record.revision, request_id: request.current.split(" ").at(-1), summary: summaryTask, marks: chosen.marks, collection: chosen.collection,
    });
    request.current = ""; setWriting(null);
    const target = projects.find(value => value.id === chosen.project);
    if (target) await api("/project-collections/" + target.id + "/links", { revision: target.revision, kind: "note", resource_id: note.id });
    setDone(note); setReload(value => value + 1);
  }
  async function save() {
    const chosen = { marks, collection, project };
    if (mode === "summary" && !summary) {
      job.current = chosen; setDialog(null); setDone(null);
      setWriting(await summarize());
      return;
    }
    await create(mode === "summary" && summary ? summary.id : null, chosen);
    setDialog(null);
  }
  async function toggle(value: Project) {
    const linkedNow = !!linked?.projects.some(row => row.id === value.id);
    const saved = await api<Project>("/project-collections/" + value.id + "/links", { revision: value.revision, kind: "file", resource_id: record.recording }, linkedNow ? "DELETE" : "POST");
    setProjects(rows => rows.map(row => row.id === value.id ? { ...row, revision: saved.revision } : row));
    setReload(count => count + 1);
  }
  const chips = [
    ...(linked?.notes ?? []).map(note => <a key={note.id} className="audio-chip" href={"?app=note&document=" + note.id}><FileText size={14} />{tr("Notiz")}: {note.title}</a>),
    ...(linked?.projects ?? []).map(value => <a key={value.id} className="audio-chip" href={"?app=projects&project=" + value.id}><FolderKanban size={14} />{tr("Material im Projekt")}: {value.title}</a>),
  ];
  return <div className="audio-links">
    {linked && <p className="audio-linked">{chips.length ? <>{tr("Verknüpft:")}{chips}</> : <span className="muted">{tr("Noch nicht verknüpft.")}</span>}</p>}
    <div className="inline-actions">
      <button className="primary" disabled={disabled || busy || !!writing} onClick={() => { setMode(summary ? "summary" : "text"); setError(""); setDone(null); setDialog("note"); }}><FileText size={16} />{tr("Notiz anlegen")}</button>
      {record.recording && <button className="secondary" disabled={disabled || busy} onClick={() => { setError(""); setDialog("projects"); }}><FolderKanban size={16} />{tr("Zum Projekt")}</button>}
    </div>
    {writing && !ended(writing) && <p role="status" className="muted">{tr("Lumen schreibt die Zusammenfassung. Danach entsteht die Notiz.")}</p>}
    {done && <p role="status">{tr("Notiz angelegt")}: {done.title} · <a href={"?app=note&document=" + done.id}>{tr("In Lumen Notes öffnen")}</a></p>}
    {error && !dialog && <p role="alert" className="error">{error}</p>}
    {dialog && <dialog ref={ref} className="audio-note-dialog" aria-labelledby="audio-links-title" onCancel={event => { event.preventDefault(); if (!busy) setDialog(null); }}>
      <div className="audio-dialog-heading"><h2 id="audio-links-title">{tr(dialog === "note" ? "Notiz in Lumen Notes anlegen" : "Aufnahme als Material zum Projekt")}</h2>
        <button aria-label={tr("Schließen")} disabled={busy} onClick={() => setDialog(null)}><X size={18} /></button></div>
      {dialog === "note" ? <form onSubmit={event => { event.preventDefault(); void run(save); }}>
        <fieldset disabled={busy}>
          <legend>{tr("Was soll in die Notiz?")}</legend>
          <label><input type="radio" name="audio-note-mode" checked={mode === "text"} onChange={() => setMode("text")} /><span>{tr("Ganzer Text")}</span></label>
          <label><input type="radio" name="audio-note-mode" checked={mode === "summary"} onChange={() => setMode("summary")} /><span>{tr("Zusammenfassung mit Beschlüssen und offenen Punkten")}<small>{tr(summary ? "Lumen hat sie schon geschrieben. Bitte prüfe sie in der Notiz." : "Lumen schreibt sie dabei. Der Text geht dafür an deine eingerichtete Text-KI.")}</small></span></label>
        </fieldset>
        <fieldset disabled={busy}>
          <label><input type="checkbox" checked={marks} disabled={!record.recording} onChange={event => setMarks(event.target.checked)} /><span>{tr("Zeitmarken behalten")}<small>{tr("Ein Klick auf eine Zeitmarke in der Notiz führt zurück zur Stelle im Ton.")}</small></span></label>
        </fieldset>
        <div className="audio-note-fields">
          <label>{tr("Sammlung in Notes")}<select value={collection} disabled={busy} onChange={event => setCollection(event.target.value)}><option value="">{tr("Ohne Sammlung")}</option>{collections.map(name => <option key={name} value={name}>{name}</option>)}</select></label>
          <label>{tr("Als Material zum Projekt")}<select value={project} disabled={busy} onChange={event => setProject(event.target.value)}><option value="">{tr("Kein Projekt")}</option>{projects.map(value => <option key={value.id} value={value.id}>{value.title}</option>)}</select></label>
        </div>
        <p className="muted">{tr("Die Notiz beginnt mit einem Verweis auf diese Aufnahme. Die Aufnahme bleibt, wo sie ist.")}</p>
        {error && <p role="alert" className="error">{error}</p>}
        <div className="audio-dialog-footer inline-actions"><button type="button" className="secondary" disabled={busy} onClick={() => setDialog(null)}>{tr("Abbrechen")}</button><button className="primary" disabled={busy}>{tr("Notiz anlegen")}</button></div>
      </form> : <>
        <p className="muted">{tr("Die Aufnahme wird im Projekt als Material sichtbar. Sie bleibt in deinem Lumen Drive.")}</p>
        {projects.length ? <ul className="audio-project-list">{projects.map(value => {
          const on = !!linked?.projects.some(row => row.id === value.id);
          return <li key={value.id}><button aria-pressed={on} disabled={busy} onClick={() => void run(() => toggle(value))}><FolderKanban size={16} /><span>{value.title}</span><small>{tr(on ? "Material · entfernen" : "Hinzufügen")}</small></button></li>;
        })}</ul> : <p className="muted">{tr("Kein Projekt, in dem du Material hinzufügen darfst.")}</p>}
        {error && <p role="alert" className="error">{error}</p>}
        <div className="audio-dialog-footer"><button className="primary" disabled={busy} onClick={() => setDialog(null)}>{tr("Fertig")}</button></div>
      </>}
    </dialog>}
  </div>;
}
