import { useEffect, useRef, useState } from "react";
import {
  Archive,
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
  Users,
  X,
} from "lucide-react";
import { api, states, type Profile, type Space, type Task } from "./api";
import { ContextPicker, type Attachment } from "./context-picker";
import { PhotoPicker, PhotoMaterial, type PhotoRef } from "./photo-material";
import { Answer } from "./conversations";
import { ProjectAutomation, type AutomationState } from "./project-automation";
import { ProjectWatch, ProjectSuggestions } from "./project-watch";
import { locale, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import "./projects.css";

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
const tabs = { notes: "Notizen", material: "Material", task: "Aufgabe", results: "Ergebnisse", watch: "Mitdenken" };
type Tab = keyof typeof tabs;

export function Projects({
  profile,
  space,
  select,
  go,
  openTask,
  reload,
  onDirty,
  openNote,
  openPhoto,
  initialId,
}: {
  profile: Profile;
  space: Space;
  select: (id: string) => void;
  go: (page: string) => void;
  openTask: (task: Task) => void;
  reload: () => Promise<void>;
  onDirty: (dirty: boolean) => void;
  openNote: (id: string) => void;
  openPhoto: (id: string) => void;
  initialId?: string;
}) {
  const [data, setData] = useState<Overview | null>(null);
  const [draft, setDraft] = useState<Item | null>(null);
  const [dirty, setDirty] = useState(false);
  const [watchDirty, setWatchDirty] = useState(false);
  const [tab, setTab] = useState<Tab>(initialId ? "material" : "notes");
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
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
  const readOnly = space.role === "reader";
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
        const result = await api<Overview>("/projects/" + space.id, undefined, undefined, controller.signal);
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
  }, [space.id, refreshKey]);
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
    if (creation) dialog.current?.showModal();
  }, [!!creation]);

  function leave() {
    return !busy && (!(dirty || watchDirty) || confirm(tr("Ungespeicherte Änderungen verwerfen?")));
  }
  function choose(item: Item) {
    if (!leave()) return;
    setDraft(item);
    setDirty(false);
    setError("");
    setNotice("");
    startKey.current = null;
    if (["project", "initiative"].includes(item.kind) && tab === "task") setTab("notes");
    if (item.kind !== "project" && tab === "watch") setTab("notes");
  }
  function change(patch: Partial<Item>) {
    setDraft((current) => current && { ...current, ...patch });
    setDirty(true);
    setNotice("");
  }
  function newItem(kind: Kind) {
    if (!leave()) return;
    setCreation({
      id: crypto.randomUUID(),
      kind,
      title: "",
      parent_id: kind === "initiative" ? space.id : initiativeId || "",
    });
    setError("");
  }
  async function create(event: React.FormEvent) {
    event.preventDefault();
    if (!creation) return;
    setBusy(true);
    setError("");
    try {
      if (creation.kind === "project") {
        const result = await api<Space>("/workspaces", { title: creation.title });
        await reload();
        select(result.id);
      } else {
        const result = await api<Item>(`/projects/${space.id}/items`, creation);
        setData(
          (current) =>
            current && {
              ...current,
              items: [...current.items.filter((item) => item.id !== result.id), result],
            },
        );
        setDraft(result);
        setDirty(false);
        setTab(result.kind === "initiative" ? "notes" : "task");
        setRefreshKey((value) => value + 1);
      }
      dialog.current?.close();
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
        `/projects/${space.id}/items/${draft.id}`,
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
    if (!draft || !saved) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<Item>(
        `/projects/${space.id}/items/${draft.id}/archive`,
        { revision: saved.revision, archived: !saved.archived },
        "PATCH",
      );
      setDraft(result);
      setDirty(false);
      setArchived(true);
      setRefreshKey((value) => value + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function configureAutomation(enabled: boolean) {
    if (!draft) return;
    setBusy(true);
    setError("");
    try {
      const automation = await api<AutomationState | null>(
        `/projects/${space.id}/items/${draft.id}/automation`,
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
    if (!draft) return;
    setBusy(true);
    setError("");
    startKey.current ||= crypto.randomUUID();
    try {
      await api(`/projects/${space.id}/items/${draft.id}/runs`, {
        revision: draft.revision,
        request_id: startKey.current,
      });
      startKey.current = null;
      setTab("results");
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
      <PageTitle eyebrow={tr("VOM VORHABEN ZUM ERGEBNIS")} title={tr("Projekte")}>
        <button className="secondary" onClick={() => newItem("project")} disabled={busy}>
          <Plus size={17} />
          {tr("Neues Projekt")}
        </button>
      </PageTitle>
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
          {tr("Archiv anzeigen")}
        </label>
        {!space.private && (
          <button className="text-button" onClick={() => go("spaces")}>
            <Users size={16} />
            {tr("Mitglieder und Rechte")}
          </button>
        )}
      </div>
      <div className="lp-workbench">
        <nav className="lp-tree" aria-label={tr("Projekte und Vorhaben")}>
          <header className="lp-column-heading">
            <h2>{tr("Projekte")}</h2>
            <span>{profile.workspaces.length}</span>
          </header>
          <div className="lp-scroll">
            {profile.workspaces.map((project) => (
              <div key={project.id}>
                <button
                  className={`lp-tree-row ${project.id === space.id && draft?.kind === "project" ? "selected" : ""}`}
                  aria-current={project.id === space.id && draft?.kind === "project" ? "true" : undefined}
                  onClick={() => {
                    if (project.id === space.id && data) choose(data.project);
                    else if (leave()) select(project.id);
                  }}
                >
                  <Folder size={18} />
                  <span>
                    <strong>{project.title}</strong>
                    <small>
                      {project.private
                        ? tr("Privater Bereich")
                        : project.role === "reader"
                          ? tr("Geteilt · Lesen")
                          : tr("Projektarbeitsraum")}
                    </small>
                  </span>
                </button>
                {project.id === space.id &&
                  items
                    .filter(
                      (item) =>
                        item.kind === "initiative" &&
                        (archived || !item.archived) &&
                        (matches(item) ||
                          items.some(
                            (child) =>
                              child.parent_id === item.id &&
                              (archived || !isArchived(child)) &&
                              matches(child),
                          )),
                    )
                    .map((item) => (
                      <button
                        key={item.id}
                        className={`lp-tree-row lp-initiative ${initiativeId === item.id ? "selected" : ""}`}
                        aria-current={initiativeId === item.id ? "true" : undefined}
                        onClick={() => choose(item)}
                      >
                        <GitBranch size={15} />
                        <span>
                          <strong>{item.title}</strong>
                          {item.archived && <small>{tr("Archiviert")}</small>}
                        </span>
                        <small>
                          {items.filter((child) => child.parent_id === item.id && !child.archived).length}
                        </small>
                      </button>
                    ))}
              </div>
            ))}
          </div>
          <footer>
            <button
              className="text-button"
              disabled={readOnly || busy || !data}
              onClick={() => newItem("initiative")}
            >
              <Plus size={16} />
              {tr("Neues Vorhaben")}
            </button>
          </footer>
        </nav>
        <section className="lp-task-list" aria-label={tr("Aufgaben")}>
          <header className="lp-column-heading">
            <div>
              <h2>{tr("Aufgaben")}</h2>
              <small>{initiative?.title || tr("Alle Vorhaben")}</small>
            </div>
            <button
              className="lp-icon"
              aria-label={tr("Neue Aufgabe")}
              disabled={readOnly || busy || !initiative || initiative.archived}
              onClick={() => newItem("manual")}
            >
              <Plus size={19} />
            </button>
          </header>
          <div className="lp-scroll">
            {!data ? (
              <p role="status">
                {loadError ? tr("Projekt konnte nicht geladen werden.") : tr("Wird geladen …")}
              </p>
            ) : shownTasks.length ? (
              shownTasks.map((item) => (
                <button
                  key={item.id}
                  className={`lp-task-row ${draft?.id === item.id ? "selected" : ""}`}
                  aria-pressed={draft?.id === item.id}
                  onClick={() => choose(item)}
                >
                  {item.state === "completed" ? (
                    <CheckCircle2 size={19} className="lp-done" />
                  ) : (
                    <Circle size={19} />
                  )}
                  <span>
                    <strong>{item.title}</strong>
                    <small>
                      {tr(kinds[item.kind])} ·{" "}
                      {isArchived(item) ? tr("Archiviert") : tr(states[item.state || ""] || "Offen")}
                    </small>
                  </span>
                  <ChevronRight size={15} />
                </button>
              ))
            ) : (
              <Empty
                icon={ListTodo}
                title={tr(search ? "Keine passenden Aufgaben" : "Noch keine Aufgaben")}
                text={tr(
                  search
                    ? "Versuche einen anderen Suchbegriff."
                    : initiative
                      ? "Lege den nächsten Schritt in diesem Vorhaben an."
                      : "Lege ein Vorhaben an und sammle darin die nächsten Schritte.",
                )}
              />
            )}
          </div>
          <footer>
            <button
              className="text-button"
              disabled={readOnly || busy || !initiative || initiative.archived}
              onClick={() => newItem("manual")}
            >
              <Plus size={16} />
              {tr("Neue Aufgabe")}
            </button>
          </footer>
        </section>
        <section className="lp-detail" aria-label={tr("Projektdetails")}>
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
                      className="lp-icon"
                      aria-label={tr(saved?.archived ? "Wiederherstellen" : "Archivieren")}
                      title={tr(saved?.archived ? "Wiederherstellen" : "Archivieren")}
                      disabled={readOnly || busy || dirty || (!saved?.archived && locked)}
                      onClick={archive}
                    >
                      {saved?.archived ? <RotateCcw size={18} /> : <Archive size={18} />}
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
              <nav className="lp-tabs" aria-label={tr("Detailansichten")}>
                {(Object.entries(tabs) as [Tab, string][])
                  .filter(([key]) => (key !== "task" || isTask) && (key !== "watch" || draft.kind === "project"))
                  .map(([key, label]) => (
                    <button
                      key={key}
                      className={tab === key ? "active" : ""}
                      aria-pressed={tab === key}
                      onClick={() => { if (!watchDirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setTab(key); }}
                    >
                      {tr(label)}
                    </button>
                  ))}
              </nav>
              <div className="lp-detail-body">
                {tab === "watch" && data && <>
                  <ProjectWatch workspace={space.id} projectRevision={data.project.revision}
                    goal={data.project.goal} notes={data.notes} disabled={locked || busy || dirty}
                    onDirty={setWatchDirty} />
                  <ProjectSuggestions workspace={space.id} openNote={id => { if (leave()) openNote(id); }} />
                </>}
                {saved && saved.revision > draft.revision && (
                  <div className="lp-conflict" role="status">
                    <p>{tr("Dieser Eintrag wurde geändert. Dein Entwurf bleibt erhalten.")}</p>
                    <button className="text-button" onClick={() => choose(saved)}>
                      {tr("Aktuelle Fassung laden")}
                    </button>
                  </div>
                )}
                {tab === "notes" && (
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
                {tab === "material" && (
                  <div className="lp-material">
                    <h3>{tr("Material für diesen Eintrag")}</h3>
                    <p>
                      {tr(
                        "Wähle Notizen und Textdateien ausdrücklich als Kontext aus. Kopien werden beim Start eines Auftrags erstellt.",
                      )}
                    </p>
                    <p>{tr("Angeheftete Fotos dienen nur als Projektmaterial. Sie werden nicht an ein KI-Modell gesendet.")}</p>
                    <div className="lp-fields">
                      <fieldset disabled={locked || busy} className="lp-material-add lp-fields">
                        <ContextPicker
                          workspace={space.id}
                          value={draft.attachments.filter((ref): ref is Attachment => ref.kind !== "photo")}
                          change={(attachments) => change({ attachments: [...attachments, ...draft.attachments.filter(ref => ref.kind === "photo")] })}
                        />
                        <span>{tr("Textkontext hinzufügen")}</span>
                        <PhotoPicker workspace={space.id} disabled={draft.attachments.length >= 20} add={ref => change({ attachments: [...draft.attachments.filter(old => old.kind !== "photo" || old.id !== ref.id), ref] })}/>
                      </fieldset>
                      {draft.attachments.map((ref, index) => (
                        <div className="lp-resource" key={ref.id + index}>
                          {ref.kind === "photo" ? <PhotoMaterial value={ref} open={id => { if (leave()) openPhoto(id); }}/> : <><FileText size={17} />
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
                                {ref.kind === "photo" ? <PhotoMaterial value={ref} open={id => { if (leave()) openPhoto(id); }}/> : <><FileText size={16} />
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
                      <button className="text-button" onClick={() => go("note")}>
                        {tr("Lumen Wissen öffnen")}
                        <ArrowUpRight size={15} />
                      </button>
                      <button className="text-button" onClick={() => go("files")}>
                        {tr("Lumen Drive öffnen")}
                        <ArrowUpRight size={15} />
                      </button>
                    </div>
                    {draft.kind === "project" && (
                      <small>
                        {data?.notes.length || 0} {tr("Notizen")} · {data?.files.length || 0}{" "}
                        {tr("Dateien im Arbeitsraum")}
                      </small>
                    )}
                  </div>
                )}
                {tab === "task" && isTask && (
                  <div className="lp-task-settings">
                    <fieldset className="lp-fields" disabled={locked || busy}>
                      <label>
                        {tr("Titel")}
                        <input
                          value={draft.title}
                          maxLength={160}
                          onChange={(e) => change({ title: e.target.value })}
                        />
                      </label>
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
                    {draft.kind === "automation" && (
                      <ProjectAutomation
                        operation={draft.operation || "analysis"}
                        interval={draft.interval_minutes || 1440}
                        schedule={saved?.automation || null}
                        locked={locked}
                        readOnly={readOnly}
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
                          disabled={locked || busy || dirty || !draft.goal.trim()}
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
                    {draft.kind !== "automation" && (
                      <button className="text-button" onClick={() => go("routines")}>
                        {tr("Wiederkehrende Abläufe in Lumen Routinen")}
                        <ArrowUpRight size={15} />
                      </button>
                    )}
                  </div>
                )}
                {tab === "results" &&
                  (isTask ? (
                    <ProjectResults
                      key={draft.id}
                      workspace={space.id}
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
                      <h3>{tr("Aufträge im Arbeitsraum")}</h3>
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
                            onClick={() => {
                              if (leave()) openTask(task);
                            }}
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
        </section>
      </div>
      <dialog
        className="lp-create-dialog"
        aria-labelledby="lp-create-title"
        ref={dialog}
        onCancel={(event) => {
          if (busy) event.preventDefault();
          else setCreation(null);
        }}
      >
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
              <button
                type="button"
                aria-label={tr("Schließen")}
                disabled={busy}
                onClick={() => {
                  dialog.current?.close();
                  setCreation(null);
                }}
              >
                <X size={20} />
              </button>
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
            <button className="primary" disabled={busy || !creation.title.trim()}>
              {tr("Anlegen")}
            </button>
          </form>
        )}
      </dialog>
    </div>
  );
}

function ProjectResults({
  workspace,
  item,
  refreshKey,
  openTask,
  readOnly,
  changed,
}: {
  workspace: string;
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
        const result = await api<Run[]>(`/projects/${workspace}/items/${item}/runs`);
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
  }, [workspace, item, refreshKey]);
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
