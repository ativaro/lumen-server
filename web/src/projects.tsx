import { useEffect, useRef, useState } from "react";
import {
  Trash2,
  ArrowUpRight,
  CheckCircle2,
  ChevronRight,
  Circle,
  FileText,
  Folder,
  GitBranch,
  ListTodo,
  Play,
  Plus,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import { api, states, type Task } from "./api";
import { ProjectTrash } from "./project-trash";
import type { Project } from "./project-collections";
import { ContextPicker, type Attachment } from "./context-picker";
import { PhotoPicker, PhotoMaterial, type PhotoRef } from "./photo-material";
import { Answer } from "./conversations";
import { ProjectAutomation, type AutomationState } from "./project-automation";
import { ProjectWatch, ProjectSuggestions } from "./project-watch";
import { locale, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import "./projects.css";
import {isDesktopPresentation} from "./app-routes";

type Kind = "project" | "initiative" | "manual" | "research" | "analysis" | "automation";
export type Item = {
  id: string;
  parent_id: string | null;
  kind: Kind;
  title: string;
  notes: string;
  goal: string;
  attachments: (Attachment | PhotoRef)[];
  depends: string[];
  done: boolean;
  due?: string | null;
  archived: boolean;
  revision: number;
  state?: string;
  operation?: "analysis" | "research";
  interval_minutes?: number;
  automation?: AutomationState | null;
};
export type Overview = {
  project: Item;
  items: Item[];
  notes: { id: string; title: string; ai_allowed?: boolean }[];
  files: { id: string; name: string }[];
  tasks: Task[];
};
type Run = Task & { snapshot: { id: string; title: string; revision: number }[] };
const kinds: Record<Kind, string> = {
  project: "Projekt",
  initiative: "Vorhaben",
  manual: "Manuell",
  research: "Recherche",
  analysis: "Analyse",
  automation: "Automation",
};
const terminal = ["open", "completed", "failed", "cancelled", "interrupted"];
type Editor = "edit" | "material" | "results" | "watch";

export function Projects({
  project,
  go,
  openTask,
  openConversation,
  onDirty,
  openNote,
  openPhoto,
  initialId,
  taskOnlyClose,
}: {
  project: Project;
  go: (page: string) => void;
  openTask: (task: Task) => void;
  openConversation: (task: Task | null) => void;
  onDirty: (dirty: boolean) => void;
  openNote: (id: string) => void;
  openPhoto: (id: string) => void;
  initialId?: string;
  taskOnlyClose?: () => void;
}) {
  const embedded=isDesktopPresentation();
  const [data, setData] = useState<Overview | null>(null);
  const [draft, setDraft] = useState<Item | null>(null);
  const [dirty, setDirty] = useState(false);
  const [closeRequested, setCloseRequested] = useState(false);
  const [watchDirty, setWatchDirty] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(initialId ? (taskOnlyClose ? "edit" : "material") : null);
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
  const [trashItem, setTrashItem] = useState<Item | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [notice, setNotice] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);
  const [creation, setCreation] = useState<{
    id: string;
    kind: Kind;
    title: string;
    parent_id: string;
  } | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const startKey = useRef<string | null>(null);
  async function openLinkedTask(task:Task, conversation=false) {
    if (embedded || !leave() || busy) return;
    setBusy(true);setError("");
    try {
      const full=await api<Task>("/tasks/"+task.id);
      if(conversation)openConversation(full);else openTask(full);
    } catch(e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const readOnly = project.role === "reader";
  const items = data?.items || [];
  const isTask = !!draft && !["project", "initiative"].includes(draft.kind);
  const initiativeId = draft?.kind === "initiative" ? draft.id : isTask ? draft?.parent_id : null;
  const initiative = items.find((item) => item.id === initiativeId);
  const saved = draft?.kind === "project" ? data?.project : items.find((item) => item.id === draft?.id);
  const isArchived = (item: Item) =>
    item.archived || !!data?.project.archived || !!items.find((parent) => parent.id === item.parent_id)?.archived;
  const locked =
    readOnly || !draft || isArchived(saved || draft) || !terminal.includes(saved?.state || "open");
  const matches = (item: Item) =>
    (item.title + " " + item.notes + " " + item.goal)
      .toLocaleLowerCase()
      .includes(search.toLocaleLowerCase().trim());
  const shownTasks = items.filter(
    (item) =>
      !["project", "initiative"].includes(item.kind) &&
      (!initiativeId || item.parent_id === initiativeId) &&
      (archived || !isArchived(item)) &&
      matches(item),
  );

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let fetching = false;
    async function fetchProject() {
      if (fetching) return;
      fetching = true;
      try {
        const result = await api<Overview>("/projects/" + project.id, undefined, undefined, controller.signal);
        if (active) {
          setData(result);
          setDraft((current) => current || result.items.find(item => item.id === initialId) || result.project);
          setLoadError("");
        }
      } catch (e) {
        if (active) setLoadError((e as Error).message);
      } finally {
        fetching = false;
      }
    }
    void fetchProject();
    const timer = setInterval(fetchProject, 5000);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [project.id, refreshKey]);
  const hasDraft = dirty || watchDirty || busy || !!creation?.title.trim();
  useEffect(() => {
    onDirty(hasDraft);
    const warn = (event: BeforeUnloadEvent) => {
      if (hasDraft) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [hasDraft, onDirty]);
  useEffect(() => {
    if (creation || editor) dialog.current?.showModal();
    else dialog.current?.close();
  }, [!!creation, !!editor]);

  function leave() {
    return !busy && (!(dirty || watchDirty || !!creation?.title.trim()) || confirm(tr("Ungespeicherte Änderungen verwerfen?")));
  }
  function choose(item: Item, mode: Editor | null = ["project", "initiative"].includes(item.kind) ? null : "edit") {
    if (!leave()) return;
    setCreation(null);
    setEditor(mode);
    setDraft(item);
    setDirty(false);
    setError("");
    setNotice("");
    startKey.current = null;
  }
  function closeEditor() {
    if (busy) return;
    if (dirty || watchDirty || creation?.title.trim()) { setCloseRequested(true); return; }
    discardEditor();
  }
  function discardEditor() {
    setCloseRequested(false);
    setCreation(null); setEditor(null); setDirty(false); setWatchDirty(false);
    if (saved) setDraft(saved);
    taskOnlyClose?.();
  }
  function change(patch: Partial<Item>) {
    setDraft((current) => current && { ...current, ...patch });
    setDirty(true);
    setNotice("");
  }
  function newItem(kind: Kind) {
    if (!leave()) return;
    setEditor(null);
    setDirty(false);
    setCreation({
      id: crypto.randomUUID(),
      kind,
      title: "",
      parent_id: kind === "initiative" ? project.id : initiativeId || "",
    });
    setError("");
  }
  async function create(event: React.FormEvent) {
    event.preventDefault();
    if (!creation) return;
    setBusy(true);
    setError("");
    try {
      {
        const result = await api<Item>(`/projects/${project.id}/items`, creation);
        setData(
          (current) =>
            current && {
              ...current,
              items: [...current.items.filter((item) => item.id !== result.id), result],
            },
        );
        setDraft(result);
        setDirty(false);
        setEditor("edit");
        setRefreshKey((value) => value + 1);
      }
      setCreation(null);
      startKey.current = null;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function save(patch: Partial<Item> = {}) {
    if (!draft) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<Item>(
        `/projects/${project.id}/items/${draft.id}`,
        { ...draft, ...patch },
        "PUT",
      );
      setDraft(result);
      setDirty(false);
      setNotice(tr("Gespeichert"));
      setRefreshKey((value) => value + 1);
      startKey.current = null;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function archive() {
    if (!trashItem) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<Item>(
        `/projects/${project.id}/items/${trashItem.id}/archive`,
        { revision: trashItem.revision, archived: !trashItem.archived },
        "PATCH",
      );
      setDraft(result);
      setDirty(false);
      setTrashItem(null);
      setArchived(true);
      setRefreshKey((value) => value + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function configureAutomation(enabled: boolean) {
    if (!draft || embedded) return;
    setBusy(true);
    setError("");
    try {
      const automation = await api<AutomationState | null>(
        `/projects/${project.id}/items/${draft.id}/automation`,
        {
          revision: draft.revision,
          routine_revision: saved?.automation?.revision || 0,
          enabled,
        },
        "PUT",
      );
      setData(
        (current) =>
          current && {
            ...current,
            items: current.items.map((item) => (item.id === draft.id ? { ...item, automation } : item)),
          },
      );
      setRefreshKey((value) => value + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function start() {
    if (!draft || embedded) return;
    setBusy(true);
    setError("");
    startKey.current ||= crypto.randomUUID();
    try {
      await api(`/projects/${project.id}/items/${draft.id}/runs`, {
        revision: draft.revision,
        request_id: startKey.current,
      });
      startKey.current = null;
      setEditor("results");
      setRefreshKey((value) => value + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const inherited = isTask
    ? [data?.project, initiative]
    : draft?.kind === "initiative"
      ? [data?.project]
      : [];

  return (
    <div className="lp-page">
      {!taskOnlyClose && <>
      <PageTitle eyebrow={tr("VOM VORHABEN ZUM ERGEBNIS")} title={project.title}/>
      <p className="lp-subtitle">{tr("Projekte, Vorhaben und ihre nächsten Schritte.")}</p>
      {((error && !creation) || loadError) && (
        <div role="alert" className="error">
          {error || loadError}
          <button onClick={() => setRefreshKey((value) => value + 1)}>{tr("Erneut laden")}</button>
        </div>
      )}
      <div className="lp-toolbar">
        <label className="lp-search">
          <Search size={18} />
          <input
            type="search"
            aria-label={tr("Projekte und Aufgaben suchen")}
            placeholder={tr("Projekte und Aufgaben suchen …")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <label className="lp-check">
          <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          {tr("Papierkorb anzeigen")}
        </label>
      </div>
      <div className="lp-project-context">
        <label>{tr("Vorhaben")}<select value={initiativeId || ""} disabled={!data} onChange={event => { const item = items.find(item => item.id === event.target.value) || data?.project; if (item) choose(item); }}>
          <option value="">{tr("Alle Vorhaben")}</option>
          {items.filter(item => item.kind === "initiative" && (archived || !isArchived(item))).map(item => <option key={item.id} value={item.id}>{item.title}{item.archived ? " · " + tr("Archiviert") : ""}</option>)}
        </select></label>
        <button disabled={readOnly || busy || !data || !!data.project.archived} onClick={() => newItem("initiative")}><Plus size={17}/>{tr("Neues Vorhaben")}</button>
        <button disabled={!data} onClick={() => { if (data) choose(initiative || data.project, "edit"); }}>{tr(initiative ? "Vorhaben bearbeiten" : "Projekt bearbeiten")}</button>
        <button disabled={!data||embedded} title={embedded?tr("Mitdenken ist in diesem Desktopfenster noch nicht verfügbar."):undefined} onClick={() => { if (data) choose(data.project, "watch"); }}>{tr("Mitdenken")}</button>
      </div>
      <div className="lp-overview">
        <section aria-label={tr("Material")}>
          <header className="lp-column-heading"><h2>{tr("Material")}</h2><button disabled={readOnly || !data || busy} onClick={() => { if (data) choose(initiative || data.project, "material"); }}><Plus size={17}/>{tr("Hinzufügen")}</button></header>
          <div className="lp-scroll">
            {[data?.project, initiative].filter((item): item is Item => !!item).map(item => <div key={item.id}>
              <h3>{item.title}</h3>
              {item.notes && <p className="lp-notes">{item.notes}</p>}
              {item.attachments.map((ref, index) => <button className="lp-resource" key={ref.id + index} onClick={() => choose(item, "material")}><FileText size={17}/><span><strong>{ref.title}</strong><small>{tr("Version")} {ref.revision}</small></span></button>)}
              {!item.attachments.length && <p className="muted">{tr("Noch kein Material angeheftet.")}</p>}
            </div>)}
            {data && <button onClick={() => choose(initiative || data.project, "material")}>{tr("Material ansehen und bearbeiten")}</button>}
          </div>
        </section>
        <section aria-label={tr("Aufgaben")}>
          <header className="lp-column-heading"><h2>{tr("Aufgaben")}</h2><button disabled={readOnly || busy || !data || !!data.project.archived} onClick={() => newItem("manual")}><Plus size={17}/>{tr("Neue Aufgabe")}</button></header>
          <div className="lp-scroll">
            {shownTasks.map(item => <button key={item.id} className="lp-task-row" onClick={() => choose(item)}>
              {item.state === "completed" ? <CheckCircle2 size={18}/> : <Circle size={18}/>}
              <span><strong>{item.title}</strong><small>{tr(kinds[item.kind])} · {tr(isArchived(item) ? "Archiviert" : states[item.state || ""] || "Offen")}{item.automation?.enabled ? " · " + tr("Wiederholt sich") : ""}</small></span><ChevronRight size={15}/>
            </button>)}
            {!shownTasks.length && <p>{tr(data ? "Noch keine passenden Aufgaben." : "Wird geladen …")}</p>}
          </div>
          <footer><button disabled={!data||embedded} title={embedded?tr("Die Auftragsansicht ist in diesem Desktopfenster noch nicht verfügbar."):undefined} onClick={() => { if (data) choose(initiative || data.project, "results"); }}>{tr("Ergebnisse ansehen")}</button></footer>
        </section>
        <section aria-label={tr("Projektgespräche")}>
          <header className="lp-column-heading"><h2>{tr("Gespräche")}</h2><button disabled={embedded} onClick={() => { if (leave()) openConversation(null); }}><Plus size={17}/>{tr("Neues Gespräch")}</button></header>
          <div className="lp-scroll">{data?.tasks.filter(task => task.conversation_id).map(task => <button key={task.id} disabled={busy||embedded} onClick={() => void openLinkedTask(task,true)}>{task.title}</button>)}</div>
        </section>
      </div>
      </>}
      <dialog ref={dialog} className="lp-editor" aria-label={tr(creation ? "Eintrag anlegen" : editor === "material" ? "Material bearbeiten" : editor === "results" ? "Ergebnisse" : editor === "watch" ? "Mitdenken" : "Eintrag bearbeiten")}
        onCancel={event => { event.preventDefault(); closeEditor(); }}>
        <button className="lp-editor-close" aria-label={tr("Schließen")} disabled={busy} onClick={closeEditor}><X size={20}/></button>
        {closeRequested && <div className="lp-conflict" role="alert"><p>{tr("Ungespeicherte Änderungen verwerfen?")}</p><button onClick={() => setCloseRequested(false)}>{tr("Weiter bearbeiten")}</button><button onClick={discardEditor}>{tr("Änderungen verwerfen")}</button></div>}
        {!creation && <section className="lp-detail" aria-label={tr("Projektdetails")}>
          {!draft ? (
            <Empty
              icon={Folder}
              title={tr("Dein Projekt im Überblick")}
              text={tr("Wähle ein Projekt, Vorhaben oder eine Aufgabe aus.")}
            />
          ) : (
            <>
              <header className="lp-detail-heading">
                <span className="eyebrow">
                  {tr(kinds[draft.kind])}
                  {isTask && initiative ? " / " + initiative.title : ""}
                </span>
                <div className="lp-detail-title">
                  <h2>{draft.title}</h2>
                  {(
                    <button
                      className="lp-trash-action"
                      aria-label={tr(saved?.archived ? "Wiederherstellen" : "In den Papierkorb")}
                      title={tr(saved?.archived ? "Wiederherstellen" : "In den Papierkorb")}
                      disabled={readOnly || busy || dirty || (!saved?.archived && locked)}
                      onClick={() => { if (saved) { setError(""); setTrashItem({...saved}); } }}
                    >
                      {saved?.archived ? <RotateCcw size={18} /> : <Trash2 size={18} />}{tr(saved?.archived ? "Wiederherstellen" : "In den Papierkorb")}
                    </button>
                  )}
                </div>
                <small>
                  {isTask
                    ? tr(states[saved?.state || ""] || "Offen")
                    : `${items.filter((item) => item.kind !== "initiative" && (draft.kind === "project" || item.parent_id === draft.id) && !isArchived(item)).length} ${tr("Aufgaben")}`}
                  {readOnly ? " · " + tr("Nur lesen") : ""}
                  {isArchived(saved || draft) ? " · " + tr("Archiviert") : ""}
                </small>
              </header>
              <div className="lp-detail-body">
                {error && <p role="alert" className="error">{error}</p>}
                {editor === "watch" && data && !embedded && <>
                  <ProjectWatch projectId={project.id} projectRevision={data.project.revision}
                    goal={data.project.goal} notes={data.notes} tasks={items.filter(item => item.kind === "manual" && !isArchived(item))} disabled={locked || busy || dirty}
                    onDirty={setWatchDirty} />
                  <ProjectSuggestions projectId={project.id} openProjectTask={id => { const item = items.find(value => value.id === id); if (item) choose(item, "edit"); }} openNote={id => { if (leave()) openNote(id); }} />
                </>}
                {saved && saved.revision > draft.revision && (
                  <div className="lp-conflict" role="status">
                    <p>{tr("Dieser Eintrag wurde geändert. Dein Entwurf bleibt erhalten.")}</p>
                    <button className="text-button" onClick={() => choose(saved, editor)}>
                      {tr("Aktuelle Fassung laden")}
                    </button>
                  </div>
                )}
                {editor === "edit" && (
                  <fieldset disabled={locked || busy} className="lp-fields">
                    {(
                      <label>
                        {tr("Titel")}
                        <input
                          value={draft.title}
                          maxLength={160}
                          onChange={(e) => change({ title: e.target.value })}
                        />
                      </label>
                    )}
                    <label>
                      {tr("Gedanken & Notizen")}
                      <textarea
                        rows={12}
                        value={draft.notes}
                        maxLength={12000}
                        placeholder={tr("Ideen, Entscheidungen und offene Fragen …")}
                        onChange={(e) => change({ notes: e.target.value })}
                      />
                    </label>
                    {isTask && <label>{tr("Fällig am · optional")}<input type="date" value={draft.due || ""} onChange={e => change({due:e.target.value || null})}/></label>}
                    {!isTask && (
                      <label>
                        {tr("Ziel")}
                        <textarea
                          rows={3}
                          value={draft.goal}
                          maxLength={8000}
                          placeholder={tr("Was soll hier erreicht werden?")}
                          onChange={(e) => change({ goal: e.target.value })}
                        />
                      </label>
                    )}
                  </fieldset>
                )}
                {editor === "material" && (
                  <div className="lp-material">
                    <h3>{tr("Material für diesen Eintrag")}</h3>
                    <p>
                      {tr(
                        "Wähle Notizen und Textdateien ausdrücklich als Kontext aus. Kopien werden beim Start eines Auftrags erstellt.",
                      )}
                    </p>
                    <p>{tr("Angeheftete Fotos dienen nur als Projektmaterial. Sie werden nicht an ein KI-Modell gesendet.")}</p>
                    <div className="lp-fields">
                      {embedded?<p className="muted">{tr("Neue Datei- und Fotoquellen können in diesem Desktopfenster noch nicht ausgewählt werden. Vorhandenes Material bleibt erhalten.")}</p>:<fieldset disabled={locked || busy} className="lp-material-add lp-fields">
                        <ContextPicker
                          value={draft.attachments.filter((ref): ref is Attachment => ref.kind !== "photo")}
                          change={(attachments) => change({ attachments: [...attachments, ...draft.attachments.filter(ref => ref.kind === "photo")] })}
                        />
                        <span>{tr("Textkontext hinzufügen")}</span>
                        <PhotoPicker disabled={draft.attachments.length >= 20} add={ref => change({ attachments: [...draft.attachments.filter(old => old.kind !== "photo" || old.id !== ref.id), ref] })}/>
                      </fieldset>}
                      {draft.attachments.map((ref, index) => (
                        <div className="lp-resource" key={ref.id + index}>
                          {ref.kind === "photo" ? embedded?<span>{ref.title} · v{ref.revision}</span>:<PhotoMaterial value={ref} open={id => { if (leave()) openPhoto(id); }}/> : <><FileText size={17} />
                          <span>
                            <strong>{ref.title}</strong>
                            <small>
                              {tr(ref.mode === "copy" ? "Kopie" : "Verknüpfung")} · v{ref.revision}
                            </small>
                          </span></>}
                          <button
                            disabled={locked || busy}
                            aria-label={tr("Entfernen: ") + ref.title}
                            onClick={() =>
                              change({ attachments: draft.attachments.filter((_, i) => i !== index) })
                            }
                          >
                            <X size={16} />
                          </button>
                        </div>
                      ))}
                    </div>
                    {inherited.some((level) => level?.attachments.length) && (
                      <div className="lp-inherited">
                        <h3>{tr("Aus Projekt und Vorhaben")}</h3>
                        {inherited.flatMap(
                          (level) =>
                            level?.attachments.map((ref) => (
                              <div className="lp-resource" key={level.id + ref.id}>
                                {ref.kind === "photo" ? embedded?<span>{ref.title} · v{ref.revision}</span>:<PhotoMaterial value={ref} open={id => { if (leave()) openPhoto(id); }}/> : <><FileText size={16} />
                                <span>
                                  <strong>{ref.title}</strong>
                                  <small>
                                    {level.title} · v{ref.revision}
                                  </small>
                                </span></>}
                              </div>
                            )) || [],
                        )}
                      </div>
                    )}
                    <div className="lp-resource-links">
                      <button className="text-button" disabled={embedded} onClick={() => go("note")}>
                        {tr("Lumen Notes öffnen")}
                        <ArrowUpRight size={15} />
                      </button>
                      <button className="text-button" disabled={embedded} onClick={() => go("files")}>
                        {tr("Lumen Drive öffnen")}
                        <ArrowUpRight size={15} />
                      </button>
                    </div>
                    {draft.kind === "project" && (
                      <small>
                        {data?.notes.length || 0} {tr("Notizen")} · {data?.files.length || 0}{" "}
                        {tr("Dateien im Projekt")}
                      </small>
                    )}
                  </div>
                )}
                {embedded&&isTask&&<p className="muted">{tr("Auftragsausführung und Ergebnisansicht sind in diesem Desktopfenster noch nicht verfügbar. Deine Aufgaben kannst du weiterhin bearbeiten und speichern.")}</p>}{editor === "edit" && isTask && (
                  <div className="lp-task-settings">
                    <fieldset className="lp-fields" disabled={locked || busy}>
                      <label>
                        {tr("Gewünschtes Ergebnis")}
                        <textarea
                          rows={5}
                          maxLength={8000}
                          value={draft.goal}
                          onChange={(e) => change({ goal: e.target.value })}
                          placeholder={tr("Beschreibe konkret, was am Ende vorliegen soll.")}
                        />
                      </label>
                      <fieldset className="lp-dependencies">
                        <legend>{tr("Benötigt vorher")}</legend>
                        {items
                          .filter(
                            (item) =>
                              !["project", "initiative"].includes(item.kind) &&
                              item.id !== draft.id &&
                              (!isArchived(item) || draft.depends.includes(item.id)),
                          )
                          .map((item) => (
                            <label className="lp-check" key={item.id}>
                              <input
                                type="checkbox"
                                checked={draft.depends.includes(item.id)}
                                onChange={(e) =>
                                  change({
                                    depends: e.target.checked
                                      ? [...draft.depends, item.id]
                                      : draft.depends.filter((id) => id !== item.id),
                                  })
                                }
                              />
                              <span>
                                {item.title}
                                <small>
                                  {isArchived(item)
                                    ? tr("Archiviert")
                                    : tr(states[item.state || ""] || "Offen")}
                                </small>
                              </span>
                            </label>
                          ))}
                        {!items.some(
                          (item) => !["project", "initiative"].includes(item.kind) && item.id !== draft.id,
                        ) && <p>{tr("Noch keine weiteren Aufgaben.")}</p>}
                      </fieldset>
                    </fieldset>
                    {["automation", "research", "analysis"].includes(draft.kind) && (
                      <ProjectAutomation
                        operation={draft.kind === "research" ? "research" : draft.kind === "analysis" ? "analysis" : draft.operation || "analysis"}
                        fixedOperation={draft.kind !== "automation"}
                        interval={draft.interval_minutes || 1440}
                        schedule={saved?.automation || null}
                        locked={locked}
                        readOnly={readOnly||embedded}
                        busy={busy}
                        dirty={dirty}
                        hasGoal={!!draft.goal.trim()}
                        change={change}
                        toggle={configureAutomation}
                      />
                    )}
                    <p className="lp-context-note">
                      {tr(
                        "Notizen, Ziele und ausgewählter Textkontext aus Projekt und Vorhaben werden beim Start mitgegeben. Angeheftete Fotos bleiben ohne KI-Freigabe.",
                      )}
                    </p>
                    {draft.kind === "manual" ? (
                      <button
                        className="secondary"
                        disabled={locked || busy || dirty}
                        onClick={() => save({ done: !draft.done })}
                      >
                        <CheckCircle2 size={17} />
                        {tr(draft.done ? "Wieder öffnen" : "Als erledigt markieren")}
                      </button>
                    ) : (
                      <>
                        <button
                          className="primary"
                          disabled={embedded || locked || busy || dirty || !draft.goal.trim()}
                          onClick={start}
                        >
                          <Play size={16} />
                          {tr(busy ? "Wird gestartet …" : "Jetzt ausführen")}
                        </button>
                        <small>
                          {tr(
                            "Recherche nutzt das ausgewählte Material. Web-Recherche und Deep Research bleiben im Desktop.",
                          )}
                        </small>
                      </>
                    )}
                  </div>
                )}
                {editor === "results" &&
                  (embedded?<p className="muted">{tr("Auftragsausführung und Ergebnisansicht sind in diesem Desktopfenster noch nicht verfügbar.")}</p>:isTask ? (
                    <ProjectResults
                      key={draft.id}
                      projectId={project.id}
                      item={draft.id}
                      refreshKey={refreshKey}
                      readOnly={readOnly}
                      openTask={(task) => {
                        if (leave()) openTask(task);
                      }}
                      changed={() => setRefreshKey((value) => value + 1)}
                    />
                  ) : (
                    <div className="lp-results-overview">
                      <h3>{tr("Aufträge im Projekt")}</h3>
                      <p>
                        {tr(
                          "Aufgabenergebnisse findest du bei der jeweiligen Aufgabe. Bisherige Aufträge bleiben hier erreichbar.",
                        )}
                      </p>
                      {data?.tasks.length ? (
                        data.tasks.map((task) => (
                          <button
                            key={task.id}
                            className="lp-task-row"
                            disabled={busy}
                            onClick={() => void openLinkedTask(task)}
                          >
                            <FileText size={18} />
                            <span>
                              <strong>{task.title}</strong>
                              <small>{tr(states[task.state])}</small>
                            </span>
                            <ArrowUpRight size={16} />
                          </button>
                        ))
                      ) : (
                        <p>{tr("Noch keine Ergebnisse")}</p>
                      )}
                    </div>
                  ))}
              </div>
              {isTask && <nav className="lp-editor-actions" aria-label={tr("Aufgabenaktionen")}>
                <button onClick={() => { if (leave()) { setDirty(false); setDraft(saved || draft); setEditor("edit"); } }}>{tr("Aufgabe bearbeiten")}</button>
                <button onClick={() => { if (leave()) { setDirty(false); setDraft(saved || draft); setEditor("material"); } }}>{tr("Material bearbeiten")}</button>
                <button disabled={embedded} onClick={() => { if (leave()) { setDirty(false); setDraft(saved || draft); setEditor("results"); } }}>{tr("Ergebnisse")}</button>
              </nav>}
              <footer className="lp-save">
                <span role="status">
                  {dirty ? tr("Ungespeicherte Änderungen") : notice || tr("Alle Änderungen gespeichert")}
                </span>
                <button
                  className="primary"
                  onClick={() => save()}
                  disabled={!dirty || locked || busy || !draft.title.trim()}
                >
                  {tr(busy ? "Wird gespeichert …" : "Speichern")}
                </button>
              </footer>
            </>
          )}
        </section>}
        {creation && (
          <form onSubmit={create}>
            <header>
              <h2 id="lp-create-title">
                {tr(
                  creation.kind === "project"
                    ? "Neues Projekt"
                    : creation.kind === "initiative"
                      ? "Neues Vorhaben"
                      : "Neue Aufgabe",
                )}
              </h2>
            </header>
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <label>
              {tr("Titel")}
              <input
                autoFocus
                required
                maxLength={creation.kind === "project" ? 80 : 160}
                value={creation.title}
                onChange={(e) => setCreation({ ...creation, title: e.target.value })}
              />
            </label>
            {!["project", "initiative"].includes(creation.kind) && <label>{tr("Vorhaben")}
              <select required value={creation.parent_id} onChange={event => setCreation({ ...creation, parent_id: event.target.value })}>
                <option value="">{tr("Vorhaben auswählen")}</option>
                {items.filter(item => item.kind === "initiative" && !isArchived(item)).map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
              </select>
              {!items.some(item => item.kind === "initiative" && !isArchived(item)) && <button type="button" onClick={() => newItem("initiative")}>{tr("Zuerst ein Vorhaben anlegen")}</button>}
            </label>}
            {!["project", "initiative"].includes(creation.kind) && (
              <label>
                {tr("Aufgabentyp")}
                <select
                  value={creation.kind}
                  onChange={(e) => setCreation({ ...creation, kind: e.target.value as Kind })}
                >
                  {(["manual", "research", "analysis", "automation"] as Kind[]).map((kind) => (
                    <option value={kind} key={kind}>
                      {tr(kinds[kind])}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="primary" disabled={busy || !creation.title.trim() || !["project", "initiative"].includes(creation.kind) && !creation.parent_id}>
              {tr("Anlegen")}
            </button>
          </form>
        )}
      </dialog>
      <ProjectTrash open={!!trashItem} restoring={!!trashItem?.archived} title={trashItem?.title || ""} busy={busy} error={error}
        cancel={() => setTrashItem(null)} submit={() => void archive()}/>
    </div>
  );
}

function ProjectResults({
  projectId,
  item,
  refreshKey,
  openTask,
  readOnly,
  changed,
}: {
  projectId: string;
  item: string;
  refreshKey: number;
  openTask: (task: Task) => void;
  readOnly: boolean;
  changed: () => void;
}) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const result = await api<Run[]>(`/projects/${projectId}/items/${item}/runs`);
        if (active) {
          setRuns(result);
          setError("");
        }
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    }
    void load();
    const timer = setInterval(load, 4000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [projectId, item, refreshKey]);
  const run = runs?.find((row) => row.id === selected) || runs?.[0];
  return (
    <div className="lp-results">
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!runs ? (
        <p role="status">{tr("Wird geladen …")}</p>
      ) : !run ? (
        <Empty
          icon={FileText}
          title={tr("Noch keine Ergebnisse")}
          text={tr("Starte eine Analyse oder Recherche. Jeder Durchlauf bleibt hier erhalten.")}
        />
      ) : (
        <>
          <label>
            {tr("Durchlauf")}
            <select value={run.id} onChange={(e) => setSelected(e.target.value)}>
              {runs.map((row) => (
                <option value={row.id} key={row.id}>
                  {new Date(row.created).toLocaleString(locale())} · {tr(states[row.state])}
                </option>
              ))}
            </select>
          </label>
          <div className="lp-run-actions">
            <span className={`task-state ${run.state}`} role="status">
              {tr(states[run.state])}
            </span>
            {!terminal.includes(run.state) && !readOnly && (
              <button
                className="text-button"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const result = await api<Task>(`/tasks/${run.id}/cancel`, {});
                    setRuns(
                      (rows) =>
                        rows?.map((row) => (row.id === result.id ? { ...row, ...result } : row)) || null,
                    );
                    changed();
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {tr("Abbrechen")}
              </button>
            )}
          </div>
          {run.error && <p className="error">{run.error}</p>}
          {run.result ? <Answer key={run.id} text={run.result} /> : <p>{tr("Noch kein Ergebnistext verfügbar.")}</p>}
          <details>
            <summary>{tr("Verwendeter Projektstand")}</summary>
            {run.snapshot.map((level) => (
              <p key={level.id}>
                {level.title} · v{level.revision}
              </p>
            ))}
          </details>
          <button className="text-button" onClick={() => openTask(run)}>
            {tr("Auftrag öffnen")}
            <ArrowUpRight size={16} />
          </button>
        </>
      )}
    </div>
  );
}
