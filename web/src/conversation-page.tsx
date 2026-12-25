import { useEffect, useRef, useState, type ReactNode } from "react";
import { LumenHalo } from "./lumen-halo";
import { ArrowDown, Ellipsis, FileText, ListTree, MessageCircle, Plus, X } from "lucide-react";
import { api, isWoken, mayRerun, stateLabel, takesWords, waitsForPart, waitsForProvider, type Said, type Task } from "./api";
import { isDesktopPresentation, isMobilePresentation, replaceRoute } from "./app-routes";
import { tr, order } from "./i18n";
import { InChat } from "./chat-links";
import { PageTitle, Empty } from "./ui";
import { ConversationMessages, ConversationHistory, useRerun, WakeStatus } from "./conversations";
import { MemorySources } from "./memory-sources";
import { ToolActivity } from "./tool-activity";
import { ToolApprovals } from "./tool-approval";
import { DECIDED, TaskSteps } from "./task-steps";
import { TaskChanges } from "./proposals";
import { SaveToFiles } from "./save-to-files";
import "./conversations.css";
import { ProjectFileUpdates } from "./project-file-updates";
import { LearnSolution } from "./learn-solution";

/** A turn of a conversation: a wake of Lumen's own continues one (it has a row of `routines`, but is no routine of hers). */
export function isConversation(task: Task) {
  return task.kind === "assistant" && (!task.routine_id || isWoken(task));
}

export function ConversationPage({ selected, select, diagnose, writable, canCreate = writable, refresh, savedTool, children, projectOnly=false, fileUpdatesVisible=true, draft='', fileAnswer, result, resultView=false }: {
  resultView?:boolean;
  result?:ReactNode;
  projectOnly?: boolean;
  fileUpdatesVisible?:boolean;
  draft?:string;
  fileAnswer?:(task:Task,sent:string)=>void;
  selected: Task | null;
  select: (task: Task | null) => void;
  diagnose: (task: Task) => void;
  writable: boolean;
  canCreate?: boolean;
  refresh: () => Promise<void>;
  savedTool: (id:string)=>void;
  children: ReactNode | ((controls: { active: boolean; stopping: boolean; stop: () => Promise<void>; say?: (text: string) => Promise<boolean> }) => ReactNode);
}) {
  const [stopping, setStopping] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [steps, setSteps] = useState(() => !resultView&&window.matchMedia("(min-width: 1001px)").matches);
  useEffect(() => {
    const wide = window.matchMedia("(min-width: 1001px)");
    const resized = () => { if (!wide.matches) setSteps(false); };
    wide.addEventListener("change", resized);
    return () => wide.removeEventListener("change", resized);
  }, []);
  const transcript = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const turn = useRef<HTMLDivElement>(null);
  const latest = useRef<HTMLDivElement>(null);
  const anchorTurn = useRef(true);
  const selectedId = useRef(selected?.id);
  selectedId.current = selected?.id;
  const [newerBelow, setNewerBelow] = useState(false);
  // Her yes to what this run held wakes the conversation (`wake::allowed`): the turn that tells how it went follows the one she reads.
  // She may have said it before she opened this turn (the address she kept, a link, the phone): a finished turn asks as it is shown.
  useEffect(() => {
    const turn = selected?.id, conversation = selected?.conversation_id;
    if (!turn || !conversation || resultView) return;
    const follow = () => void api<Task>("/conversations/" + conversation).then(latest => {
      if (isWoken(latest) && latest.parent_id === turn && selectedId.current === turn) { replaceRoute(); (fileAnswer ?? select)(latest, ""); }
    }, () => undefined);
    if (["completed", "failed", "cancelled", "interrupted"].includes(selected?.state ?? "")) follow();
    window.addEventListener(DECIDED, follow);
    return () => window.removeEventListener(DECIDED, follow);
  }, [selected?.id, selected?.conversation_id, resultView]);
  function measure() {
    const view = transcript.current, end = latest.current;
    setNewerBelow(!!view && !!end && end.getBoundingClientRect().bottom > view.getBoundingClientRect().bottom - 8);
  }
  function reading() { anchorTurn.current = false; }
  function goToLatest() {
    reading();
    const view = transcript.current, end = latest.current;
    if (view && end) view.scrollTop += end.getBoundingClientRect().bottom - view.getBoundingClientRect().bottom + 20;
    measure();
  }
  const waiting = selected?.state === "waiting_approval";
  const needsDecision = waiting && !waitsForPart(selected);
  useEffect(() => {
    setError("");
    setStopping(false);
    setSaving(false);
    anchorTurn.current = true;
    const view = transcript.current;
    if (!view || !content.current) return;
    const position = () => {
      const style = getComputedStyle(view);
      const top = parseFloat(style.paddingTop), bottom = parseFloat(style.paddingBottom);
      view.style.setProperty("--turn-height", Math.max(0, view.clientHeight - top - bottom) + "px");
      if (anchorTurn.current && turn.current) {
        view.scrollTop += turn.current.getBoundingClientRect().top - view.getBoundingClientRect().top - top;
        // What waits for her yes is in view at once, also below a long question; on a phone the page scrolls there.
        if (needsDecision) turn.current.querySelector(".conversation-asks")?.scrollIntoView({ block: "nearest" });
      }
      measure();
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(content.current);
    observer.observe(view);
    return () => observer.disconnect();
  }, [selected?.id, needsDecision]);
  const active = !!selected && !["completed", "failed", "cancelled", "interrupted"].includes(selected.state);
  async function stop() {
    if (!selected || !active || stopping || !writable) return;
    const id = selected.id;
    setStopping(true); setError("");
    try {
      const next = await api<Task>("/tasks/" + id + "/cancel", {});
      if (selectedId.current === id) { select(next); await refresh(); }
    }
    catch (e) { if (selectedId.current === id) setError((e as Error).message); }
    finally { if (selectedId.current === id) setStopping(false); }
  }
  // Dazwischenreden: from the browser only, as the server takes it.
  const browser = !isDesktopPresentation() && !isMobilePresentation();
  const sayKey = useRef({ text: "", key: "" });
  /** `true` once the message stands at the run shown here. */
  const say = browser && writable && selected && takesWords(selected) ? async (text: string) => {
    const id = selected.id;
    // The same text again after a failed attempt is the same message.
    if (sayKey.current.text !== text) sayKey.current = { text, key: crypto.randomUUID() };
    setError("");
    try {
      const next = await api<Task>("/tasks/" + id + "/say", { text, key: sayKey.current.key });
      sayKey.current = { text: "", key: "" };
      if (selectedId.current !== id) return false;
      select(next);
      return true;
    } catch (e) {
      if (selectedId.current === id) { setError((e as Error).message); await refresh(); }
      return false;
    }
  } : undefined;
  /** A message the run did not read any more becomes the ordinary next one. */
  const resend = browser && writable && selected && !active ? async (said: Said) => {
    const id = selected.id;
    setError("");
    try {
      const next = await api<Task>("/tasks", { prompt: said.text, parent_id: id, idempotency_key: said.key });
      if (selectedId.current !== id) return;
      if (fileAnswer) fileAnswer(next, said.text); else select(next);
      await refresh();
    } catch (e) { if (selectedId.current === id) setError((e as Error).message); }
  } : undefined;
  /** „Erneut versuchen“ at the answer that failed or was stopped. */
  const rerun = useRerun();
  const again = writable && selected && selected.state !== "completed" && mayRerun(selected) ? async () => {
    const id = selected.id;
    setError("");
    try {
      const next = await rerun(selected);
      if (selectedId.current !== id) return;
      select(next);
      await refresh();
    } catch (e) { if (selectedId.current === id) setError((e as Error).message); }
  } : undefined;
  const changes = selected && !projectOnly && <TaskChanges key={"changes-" + selected.id} taskId={selected.id} writable={writable}/>;
  const materials = selected && <>
    <summary><FileText size={15}/>{tr("Quellen")}</summary>
    {selected.inbox_context&&<p><a href={selected.inbox_context.url}>{selected.inbox_context.title} · {tr("In Lumen Inbox öffnen")}</a></p>}
    {!!selected.attachments?.length && <section><h3>{tr("Verwendeter Kontext")}</h3>
      {selected.attachments.map((a, i) => <p key={i}>{a.title}<small>{tr("Version")} {a.revision} · {tr(a.mode === "copy" ? "Kopie" : "Verknüpfung")}</small></p>)}
    </section>}
  </>;
  // The steps and what waits for her yes stand below the question they answer; in a woken turn they are the turn's
  // before, so they stay above the continuation.
  const cards = selected && <div className="conversation-asks">
    {needsDecision && <p className="decision-status" role="status">{tr("Lumen wartet auf deine Entscheidung.")}</p>}
    <TaskSteps key={"acts-" + selected.id} task={selected.id} from={isWoken(selected) ? selected.parent_id ?? undefined : undefined} state={selected.waits_for_part ? "running" : waitsForProvider(selected) ? "waiting_provider" : selected.state}>
      {needsDecision && <ToolApprovals key={selected.id} task={selected.id} writable={writable} plans={selected.infrastructure_plans} service={selected.waits_for_service}/>}
    </TaskSteps>
    {needsDecision && changes}
  </div>;
  return <>
    {!resultView&&<PageTitle eyebrow="" title={selected?.conversation_title ?? selected?.title ?? tr("Neues Gespräch")}>
      <button aria-label={tr("Arbeitsschritte")} aria-expanded={steps} aria-controls="conversation-steps" onClick={() => setSteps(value => !value)}><ListTree size={17}/>{tr("Arbeitsschritte")}</button>
      {!projectOnly&&<button onClick={() => select(null)} disabled={!canCreate}><Plus size={17}/>{tr("Neues Gespräch")}</button>}
    </PageTitle>}
    {resultView&&<div className="lpo-controls"><button aria-expanded={steps} aria-controls="conversation-steps" onClick={()=>setSteps(s=>!s)}><ListTree size={17}/>{tr("Arbeitsschritte")}</button></div>}
    <div className={"conversation-layout" + (steps ? "" : " steps-hidden")+(resultView?" lpo-result-layout":"")}>
      <section className="conversation-main" aria-label={tr("Gespräch")}>
        <div className={needsDecision ? "conversation-scroll awaiting-decision" : "conversation-scroll"}>
        <div className="conversation-transcript" ref={transcript} tabIndex={0} aria-label={tr("Gesprächsverlauf")}
          onScroll={measure} onWheel={reading} onTouchStart={reading}
          onPointerDown={reading} onKeyDown={e => {
            if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e.key)) reading();
          }}>
        <div ref={content}>
        {selected ? <>
          {!resultView&&<ConversationHistory key={"history-" + selected.id} task={selected} dialog/>}
          <div className="conversation-current-turn" ref={turn}>
          {(resultView || isWoken(selected)) && cards}
          {resultView?result:<ConversationMessages key={"messages-" + selected.id} task={selected} result={result} resend={resend} again={again} cards={isWoken(selected) ? undefined : cards}>
          {projectOnly ? <details className="conversation-materials">{materials}</details>
            : <MemorySources key={"sources-" + selected.id} task={selected} writable={writable}>{materials}</MemorySources>}
          {!projectOnly && <details className="conversation-more" onKeyDown={e => { if (e.key === "Escape") { e.currentTarget.open = false; e.currentTarget.querySelector("summary")?.focus(); } }}>
            <summary aria-label={tr("Weitere Antwortaktionen")} title={tr("Weitere Antwortaktionen")}><Ellipsis size={18}/></summary>
            <div>
            {writable && selected.state === "completed" && selected.result && <LearnSolution key={"learn-" + selected.id} task={selected}/>}
            {selected.artifact_id && <><SaveToFiles key={selected.artifact_id} file={selected.artifact_id} writable={writable}/><a href={"/api/files/" + selected.artifact_id + "/content"}>{tr("Ergebnisdatei herunterladen")}</a></>}
            {canCreate && <button disabled={saving} onClick={async () => {
              setSaving(true); setError("");
              try { const entry = await api<{id:string}>("/code-library/from-task/" + selected.id, {}); if (selectedId.current === selected.id) savedTool(entry.id); }
              catch (e) { if (selectedId.current === selected.id) setError((e as Error).message); }
              finally { if (selectedId.current === selected.id) setSaving(false); }
            }}>{tr("Als Werkzeug speichern")}</button>}
            </div>
          </details>}
          </ConversationMessages>}
          {!resultView&&!projectOnly&&selected.conversation_id&&<InChat closed kind="conversation" id={selected.conversation_id} title={selected.conversation_title??selected.title}/>}
          {resultView&&<details><summary>{tr("Gesprächsverlauf und Auftrag")}</summary><ConversationHistory key={"history-" + selected.id} task={selected} dialog/>{isWoken(selected) ? <WakeStatus created={selected.created}/> : <p>{order(selected.prompt)}</p>}</details>}
          {!needsDecision && changes}
          {error && <p className="error" role="alert">{error}</p>}
          <div ref={latest}/>
          </div>
        </> : <Empty icon={MessageCircle} title={tr("Was möchtest du besprechen?")} text={tr("Stelle eine Frage oder knüpfe an ein Gespräch an.")}/>}
        </div>
        </div>
        {!resultView && newerBelow && <button className="conversation-latest" onClick={goToLatest} aria-label={tr("Zur neuesten Nachricht")}><ArrowDown size={16}/>{tr("Zur neuesten Nachricht")}</button>}
        </div>
        {fileUpdatesVisible && writable && !active && selected?.project_context && <ProjectFileUpdates key={selected.id} task={selected} select={fileAnswer??select} draft={draft} embedded={projectOnly}/>}
        {writable && <div className="conversation-composer">{typeof children === "function" ? children({ active, stopping, stop, say }) : children}</div>}
        {!writable && <p className="muted">{tr("Du hast hier Leserechte.")}</p>}
      </section>
      <aside id="conversation-steps" className="conversation-context" aria-label={tr("Arbeitsschritte")} hidden={!steps}>
        <div className="conversation-step-heading"><h2>{tr("Arbeitsschritte")}</h2><button aria-label={tr("Schließen")} onClick={() => setSteps(false)}><X size={17}/></button></div>
        {steps && (selected ? <>
          <p className="conversation-progress" role="status"><LumenHalo active={active && !waiting && !waitsForProvider(selected)}/>{tr(stateLabel(selected))}</p>
          <ToolActivity key={"tools-" + selected.id} task={selected} expanded openPart={async id => { try { diagnose(await api<Task>("/tasks/" + id)); } catch (e) { setError((e as Error).message); } }}/>
          {!projectOnly&&<button className="text-button" onClick={() => diagnose(selected)}>{tr("Ausführung prüfen")}</button>}
        </> : <p>{tr("Noch keine Arbeitsschritte.")}</p>)}
      </aside>
    </div>
  </>;
}
