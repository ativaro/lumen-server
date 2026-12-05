import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Play,
  Square,
  RotateCcw,
  Clock,
  MessageCircle,
  Check,
  LoaderCircle,
  X,
  Plus,
  ArrowUpRight,
} from "lucide-react";
import { tr, locale } from "./i18n";
import { api, states, stateLabel, waitsForPart, type Task } from "./api";
import { PageTitle, Empty } from "./ui";
import { Answer, ConversationHistory, ProviderNote } from "./conversations";
import { TaskHandoff } from "./handoffs";
import { ComputerEffects, ToolApprovals } from "./tool-approval";
import { TaskChanges } from "./proposals";
import { ToolActivity } from "./tool-activity";
import { MemorySources } from "./memory-sources";
import { DesktopSend } from "./desktop-send";
import { SpokenAudio } from "./media";
import { SaveToFiles } from "./save-to-files";
import "./task-center.css";

const terminal = new Set(["completed", "failed", "cancelled", "interrupted"]);
const waiting = new Set([
  "queued",
  "waiting_device",
  "waiting_approval",
  "paused",
  "pause_requested",
]);
function origin(task: Task) {
  return task.delegated_by
    ? "Teilauftrag"
    : task.routine_id || task.project_kind === "automation"
    ? "Automation"
    : task.project_item_id
      ? "Projekt"
      : task.kind === "assistant"
        ? "Gespräch"
        : "Einzelauftrag";
}
function statusDetail(task: Task) {
  switch (task.state) {
    case "queued":
      return "Wartet auf einen freien Ausführungsplatz. Startet automatisch.";
    case "running":
      return task.result
        ? "Lumen arbeitet. Das bisherige Ergebnis wird laufend aktualisiert."
        : "Der Server verarbeitet den Auftrag.";
    case "waiting_device":
      return "Das ausgewählte Gerät muss den Auftrag noch übernehmen.";
    case "device_running":
      return "Der Auftrag wird auf dem verbundenen Desktop ausgeführt.";
    case "waiting_approval":
      return waitsForPart(task)
        ? "Dieser Lauf wartet auf einen Teilauftrag und macht danach selbst weiter."
        : "Dieser Auftrag wartet auf deine Entscheidung. Nach sieben Tagen ohne Antwort gilt sie als abgelehnt.";
    case "paused":
      return "Die Ausführung ist angehalten.";
    case "pause_requested":
      return "Die laufende Ausführung wird angehalten.";
    case "cancelled":
      return "Dieser Durchlauf wurde gestoppt. Frühere Ergebnisse bleiben erhalten.";
    case "failed":
      return "Der Auftrag konnte nicht abgeschlossen werden. Prüfe den Fehler und starte ihn bei Bedarf erneut.";
    case "interrupted":
      return "Die Ausführung wurde unterbrochen. Prüfe das bisherige Ergebnis vor einem neuen Durchlauf.";
    default:
      return "Dieser Durchlauf ist abgeschlossen.";
  }
}
function time(value?: string) {
  return value ? new Date(value).toLocaleString(locale()) : "—";
}

export function TaskCenter({
  tasks,
  selected,
  select,
  refresh,
  writable,
  userId,
  newTask,
  openSource,
  openConversation,
  loadMore,
  children,
}: {
  tasks: Task[];
  selected: Task | null;
  select: (task: Task | null) => void;
  refresh: () => Promise<void>;
  writable: boolean;
  userId: string;
  newTask: () => void;
  openSource: (page: string) => void;
  openConversation: (task: Task) => void;
  loadMore?: () => void;
  children: ReactNode;
}) {
  const [filter, setFilter] = useState("all"),
    [source, setSource] = useState("all"),
    [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const inFlight = useRef(false);
  const request = useRef<{ task: string; id: string } | null>(null);
  const [events, setEvents] = useState<
    { id: number; kind: string; created: string; payload: { state?: string } }[]
  >([]);
  useEffect(() => {
    let active = true;
    setError("");
    setEvents([]);
    if (selected)
      api<typeof events>("/tasks/" + selected.id + "/events")
        .then((rows) => {
          if (active) setEvents(rows);
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [selected?.id, selected?.updated, selected?.state]);
  // A row of the list is no task: a phone's list carries only a few fields of each. The details always show the
  // task itself, read when it is chosen (a row, or the link of a subtask, its run or an earlier run).
  const wanted = useRef<string | null>(null);
  const [opening, setOpening] = useState<string | null>(null);
  const [opened, setOpened] = useState(0);
  const list = useRef<HTMLElement>(null);
  const detail = useRef<HTMLElement>(null);
  async function openTask(id: string) {
    wanted.current = id;
    setOpening(id);
    try {
      setError("");
      const task = await api<Task>("/tasks/" + id);
      if (wanted.current !== id) return;
      select(task);
      setOpened((count) => count + 1);
    } catch (e) {
      if (wanted.current === id) setError((e as Error).message);
    } finally {
      if (wanted.current === id) setOpening(null);
    }
  }
  function leave() {
    wanted.current = null;
    setOpening(null);
  }
  // A late answer must not select a task after the person has left this view.
  useEffect(() => () => { wanted.current = null; }, []);
  // On a narrow screen the details stand below the list, which scrolls by itself: bring the chosen task into view.
  useEffect(() => {
    if (selected && window.matchMedia("(max-width: 900px)").matches)
      detail.current?.scrollIntoView({ block: "start" });
  }, [selected?.id, opened]);
  async function control(operation: "cancel" | "rerun" | "disable-automation") {
    if (!selected || inFlight.current) return;
    if (
      operation === "disable-automation" &&
      !confirm(
        tr(
          "Automation deaktivieren? Laufende Durchläufe werden gestoppt und weitere automatische Starts verhindert.",
        ),
      )
    )
      return;
    if (
      operation === "rerun" &&
      !confirm(
        tr(
          selected.project_item_id
            ? "Neuen Durchlauf mit der aktuellen Projektfassung starten? Bisherige Ergebnisse bleiben erhalten."
            : "Neuen Durchlauf starten? Bisherige Ergebnisse bleiben erhalten; angehängter Kontext wird erneut verwendet.",
        ),
      )
    )
      return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      if (operation === "rerun" && request.current?.task !== selected.id)
        request.current = { task: selected.id, id: crypto.randomUUID() };
      const body =
        operation === "rerun"
          ? { revision: selected.revision, request_id: request.current!.id }
          : operation === "disable-automation"
            ? { revision: selected.current_routine_revision }
            : {};
      const next = await api<Task>(
        "/tasks/" + selected.id + "/" + operation,
        body,
      );
      request.current = null;
      select(next);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  const shown = tasks.filter(
    (t) =>
      (source === "all" || origin(t) === source) &&
      (filter === "all" ||
        (filter === "active" && !terminal.has(t.state)) ||
        (filter === "waiting" && waiting.has(t.state)) ||
        (filter === "done" && t.state === "completed") ||
        (filter === "failed" && ["failed", "interrupted"].includes(t.state))) &&
      [t.title, t.routine_name, t.project_item_title]
        .join(" ")
        .toLocaleLowerCase()
        .includes(query.toLocaleLowerCase()),
  );
  const activeCount = tasks.filter((t) => !terminal.has(t.state)).length;
  const canRerun =
    selected &&
    selected.kind !== "compose_pdf" &&
    writable &&
    !selected.lumens_text &&
    (selected.actor_id === userId || !!selected.project_item_id) &&
    (terminal.has(selected.state) ||
      (selected.state === "paused" &&
        !selected.routine_id &&
        !selected.project_item_id));
  return (
    <>
      <PageTitle
        eyebrow={tr("WARTUNG & DIAGNOSE")}
        title={tr("Aufträge prüfen")}
      >
        <button
          className="secondary"
          disabled={!writable || busy}
          onClick={() => {
            setFilter("all");
            setSource("all");
            setQuery("");
            leave();
            newTask();
          }}
        >
          <Plus size={17} />
          {tr("Neuer Auftrag")}
        </button>
      </PageTitle>
      <div className="task-overview">
        <strong>
          {activeCount} {tr("aktiv")}
        </strong>
        <span>
          {tr(
            "Ausführungen, Fehler und Freigaben prüfen.",
          )}
        </span>
      </div>
      <div className="task-filters">
        <input
          aria-label={tr("Aufträge suchen")}
          placeholder={tr("Aufträge suchen …")}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <select
          aria-label={tr("Auftragsstatus")}
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          {[
            ["all", "Alle Zustände"],
            ["active", "Aktiv"],
            ["waiting", "Warten"],
            ["done", "Abgeschlossen"],
            ["failed", "Fehler und Unterbrechungen"],
          ].map(([value, label]) => (
            <option key={value} value={value}>
              {tr(label)}
            </option>
          ))}
        </select>
        <select
          aria-label={tr("Herkunft")}
          value={source}
          onChange={(e) => setSource(e.target.value)}
        >
          <option value="all">{tr("Jede Herkunft")}</option>
          {["Gespräch", "Automation", "Projekt", "Teilauftrag", "Einzelauftrag"].map((s) => (
            <option key={s} value={s}>
              {tr(s)}
            </option>
          ))}
        </select>
      </div>
      {error && !selected && (
        <p role="alert" className="error">
          {tr(error)}
        </p>
      )}
      <div className="task-center">
        <section className="task-center-list" aria-label={tr("Auftragsliste")} ref={list}>
          {shown.length ? (
            shown.map((t) => (
              <button
                key={t.id}
                className={
                  "task-row" + ((opening ?? selected?.id) === t.id ? " active" : "")
                }
                aria-pressed={selected?.id === t.id}
                aria-busy={opening === t.id}
                onClick={() => openTask(t.id)}
                disabled={busy}
              >
                <span className={"task-state " + t.state}>
                  {t.state === "completed" ? (
                    <Check size={18} />
                  ) : ["running", "device_running"].includes(t.state) ? (
                    <LoaderCircle className="spin" size={18} />
                  ) : waiting.has(t.state) ? (
                    <Clock size={18} />
                  ) : (
                    <MessageCircle size={18} />
                  )}
                </span>
                <span>
                  <strong>{t.title}</strong>
                  <small>
                    {tr(stateLabel(t))} · {tr(origin(t))}
                    {t.manual_run ? " · " + tr("Einmalig") : ""}
                  </small>
                  <small>
                    {t.routine_name || t.project_item_title || time(t.created)}
                  </small>
                </span>
              </button>
            ))
          ) : (
            <Empty
              icon={MessageCircle}
              title={tr("Keine passenden Aufträge")}
              text={tr("Ändere den Filter oder starte einen neuen Auftrag.")}
            />
          )}
          {loadMore && (
            <button onClick={loadMore}>{tr("Ältere Aufträge laden")}</button>
          )}
        </section>
        {selected ? (
          <section
            className="task-detail task-center-detail"
            aria-label={tr("Auftragsdetails")}
            ref={detail}
          >
            <div className="section-title">
              <span className="eyebrow">
                {tr(stateLabel(selected))}
              </span>
              <button
                aria-label={tr("Details schließen")}
                onClick={() => {
                  leave();
                  select(null);
                  list.current?.scrollIntoView({ block: "nearest" });
                }}
                disabled={busy}
              >
                <X size={18} />
              </button>
            </div>
            <h2>{selected.title}</h2>
            <p className="task-live-status" role="status">
              {["running", "device_running"].includes(selected.state) && (
                <LoaderCircle className="spin" size={17} />
              )}{" "}
              {tr(statusDetail(selected))}
            </p>
            <div className="task-primary-actions">
              {selected.kind === "compose_pdf" && <button onClick={() => openSource("translate")}>{tr("Lumen Compose öffnen")}</button>}
              {selected.kind === "assistant" && !selected.routine_id && !selected.project_item_id && !selected.delegated_by && (
                <button onClick={() => openConversation(selected)}>{tr("Zum Gespräch")}</button>
              )}
              {!terminal.has(selected.state) && (
                <button
                  disabled={!writable || busy}
                  onClick={() => control("cancel")}
                >
                  <Square size={16} />
                  {tr("Durchlauf stoppen")}
                </button>
              )}
              {canRerun && (
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => control("rerun")}
                >
                  <RotateCcw size={16} />
                  {tr(
                    selected.routine_id
                      ? "Einmal erneut ausführen"
                      : selected.state === "failed" ||
                          selected.state === "interrupted"
                        ? "Erneut versuchen"
                        : "Neu ausführen",
                  )}
                </button>
              )}
              {selected.waits_for_service && writable && (
                <button
                  className="primary"
                  onClick={() => openSource("settings")}
                >
                  {tr("Dienstanfrage prüfen")}
                </button>
              )}
            </div>
            {error && (
              <p role="alert" className="error">
                {tr(error)}
              </p>
            )}
            <dl className="task-facts">
              <div>
                <dt>{tr("Herkunft")}</dt>
                <dd>
                  {tr(origin(selected))}
                  {selected.routine_name || selected.project_item_title
                    ? " · " +
                      (selected.routine_name || selected.project_item_title)
                    : ""}
                </dd>
              </div>
              <div>
                <dt>{tr("Ausführung auf")}</dt>
                <dd>
                  {selected.target === "server"
                    ? "Lumen Server"
                    : "Lumen Desktop"}
                </dd>
              </div>
              <div>
                <dt>{tr("Angelegt")}</dt>
                <dd>{time(selected.created)}</dd>
              </div>
              <div>
                <dt>{tr("Letzte Aktivität")}</dt>
                <dd>{time(selected.updated)}</dd>
              </div>
            </dl>
            {selected.delegated_by && (
              <button
                className="secondary"
                disabled={busy}
                onClick={() => openTask(selected.delegated_by!)}
              >
                {tr("Zum Hauptauftrag")}
                <ArrowUpRight size={15} />
              </button>
            )}
            {selected.rerun_of && (
              <button
                className="secondary"
                disabled={busy}
                onClick={() => openTask(selected.rerun_of!)}
              >
                {tr("Vorherigen Durchlauf öffnen")}
                <ArrowUpRight size={15} />
              </button>
            )}
            {(selected.project_item_id || selected.routine_id) && (
              <div className="task-origin-actions">
                <button
                  onClick={() =>
                    openSource(
                      selected.project_item_id ? "projects" : "routines",
                    )
                  }
                >
                  {tr(
                    selected.project_item_id
                      ? "Projekt öffnen"
                      : "Automation öffnen",
                  )}
                  <ArrowUpRight size={15} />
                </button>
                {selected.routine_id && selected.routine_enabled != null && (
                  <span className="muted">
                    {tr(
                      selected.routine_enabled
                        ? "Automation ist aktiv"
                        : "Automation ist deaktiviert",
                    )}
                  </span>
                )}
                {selected.routine_enabled &&
                  writable &&
                  selected.current_routine_revision && (
                    <button
                      disabled={busy}
                      onClick={() => control("disable-automation")}
                    >
                      {tr("Automation deaktivieren")}
                    </button>
                  )}
              </div>
            )}
            <ToolActivity key={"tools-"+selected.id} task={selected} openPart={openTask} />
            <MemorySources key={"sources-"+selected.id} task={selected} />
            {selected.error && (
              <p role="alert" className="error">
                {tr(selected.error)}
              </p>
            )}
            <ProviderNote task={selected} />
            <details className="task-input">
              <summary>{tr("Auftrag und verwendeter Kontext")}</summary>
              <ConversationHistory task={selected} />
              <div className="user-message">{selected.prompt}</div>
              {selected.attachments?.map((a, i) => (
                <p key={i} className="muted">
                  {a.title} · {tr(a.mode === "copy" ? "Kopie" : "Verknüpfung")}{" "}
                  · {tr("Version")} {a.revision}
                </p>
              ))}
            </details>
            {selected.result && (
              <>
                <h3>
                  {tr(
                    selected.state === "completed"
                      ? "Ergebnis"
                      : "Bisheriges Ergebnis",
                  )}
                </h3>
                <Answer key={selected.id} text={selected.result} />
              </>
            )}
            {selected.kind === "speech" &&
              selected.state === "completed" &&
              selected.artifact_id && (
                <SpokenAudio
                  key={selected.artifact_id}
                  file={selected.artifact_id}
                />
              )}
            {selected.artifact_id && (
              <div className="inline-actions">
                <SaveToFiles
                  key={selected.artifact_id}
                  file={selected.artifact_id}
                  writable={writable}
                />
                <a
                  className="secondary"
                  href={"/api/files/" + selected.artifact_id + "/content"}
                >
                  {tr("Ergebnisdatei herunterladen")}
                </a>
                {writable && <DesktopSend fileId={selected.artifact_id} />}
              </div>
            )}
          {selected.has_computer_effects && <ComputerEffects key={"effects-"+selected.id} task={selected.id} revision={selected.revision} writable={writable}/>}
          {selected.state === "waiting_approval" && <ToolApprovals key={"approvals-"+selected.id} task={selected.id} writable={writable} hasEffects={selected.has_computer_effects} waitsForService={selected.waits_for_service}/>}
            <TaskChanges taskId={selected.id} writable={writable} />
            {writable && <TaskHandoff task={selected} refresh={refresh} />}
            <details className="task-events">
              <summary>{tr("Verlauf dieses Durchlaufs")}</summary>
              <ol>
                {events.map((e) => (
                  <li key={e.id}>
                    <time dateTime={e.created}>{time(e.created)}</time>
                    <span>
                      {tr(
                        e.kind === "task.created"
                          ? "Auftrag angelegt"
                          : e.kind === "task.rerun"
                            ? "Neuer Durchlauf angelegt"
                            : e.kind === "task.completed"
                              ? "Abgeschlossen"
                              : e.payload.state
                                ? (states[e.payload.state] ?? e.payload.state)
                                : "Status aktualisiert",
                      )}
                    </span>
                  </li>
                ))}
              </ol>
            </details>
            {selected.kind === "assistant" &&
              selected.state === "completed" &&
              writable && (
                <div className="task-compose">
                  <h3>{tr("Gespräch fortsetzen")}</h3>
                  {children}
                </div>
              )}
          </section>
        ) : (
          <section
            className="task-center-detail task-compose"
            aria-label={tr("Neuer Auftrag")}
          >
            <h2>
              <Play size={19} />
              {tr("Neuer Auftrag")}
            </h2>
            <p className="muted">
              {tr("Beschreibe, was Lumen auf dem Server ausführen soll.")}
            </p>
            {writable ? (
              children
            ) : (
              <p>
                {tr(
                  "Du hast hier Leserechte. Aufträge starten oder steuern können Bearbeiter und Verwalter.",
                )}
              </p>
            )}
          </section>
        )}
      </div>
    </>
  );
}
