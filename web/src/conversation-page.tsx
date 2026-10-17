import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowDown, MessageCircle, Plus, Square } from "lucide-react";
import { api, states, type Task } from "./api";
import { tr } from "./i18n";
import { PageTitle, Empty } from "./ui";
import { Answer, ConversationHistory } from "./conversations";
import { MemorySources } from "./memory-sources";
import { ToolActivity } from "./tool-activity";
import { TaskChanges } from "./proposals";
import { SaveToFiles } from "./save-to-files";
import "./conversations.css";
import { LearnSolution } from "./learn-solution";

export function isConversation(task: Task) {
  return task.kind === "assistant" && !task.project_item_id && !task.routine_id && !task.watch_snapshot;
}

export function ConversationPage({ selected, select, diagnose, writable, canCreate = writable, refresh, savedTool, children }: {
  selected: Task | null;
  select: (task: Task | null) => void;
  diagnose: (task: Task) => void;
  writable: boolean;
  canCreate?: boolean;
  refresh: () => Promise<void>;
  savedTool: (id:string)=>void;
  children: ReactNode;
}) {
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState("");
  const transcript = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const turn = useRef<HTMLDivElement>(null);
  const latest = useRef<HTMLDivElement>(null);
  const anchorTurn = useRef(true);
  const [newerBelow, setNewerBelow] = useState(false);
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
  useEffect(() => {
    setError("");
    anchorTurn.current = true;
    const view = transcript.current;
    if (!view || !content.current) return;
    const position = () => {
      const style = getComputedStyle(view);
      const top = parseFloat(style.paddingTop), bottom = parseFloat(style.paddingBottom);
      view.style.setProperty("--turn-height", Math.max(0, view.clientHeight - top - bottom) + "px");
      if (anchorTurn.current && turn.current) {
        view.scrollTop += turn.current.getBoundingClientRect().top - view.getBoundingClientRect().top - top;
      }
      measure();
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(content.current);
    observer.observe(view);
    return () => observer.disconnect();
  }, [selected?.id]);
  const active = selected && !["completed", "failed", "cancelled", "interrupted"].includes(selected.state);
  return <>
    <PageTitle eyebrow={tr("DEIN GESPRÄCH MIT LUMEN")} title={selected?.conversation_title ?? selected?.title ?? tr("Gespräche")}>
      <button onClick={() => select(null)} disabled={!canCreate}><Plus size={17}/>{tr("Neues Gespräch")}</button>
    </PageTitle>
    <div className="conversation-layout">
      <section className="conversation-main" aria-label={tr("Gespräch")}>
        <div className="conversation-scroll">
        <div className="conversation-transcript" ref={transcript} tabIndex={0} aria-label={tr("Gesprächsverlauf")}
          onScroll={measure} onWheel={reading} onTouchStart={reading}
          onPointerDown={reading} onKeyDown={e => {
            if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e.key)) reading();
          }}>
        <div ref={content}>
        {selected ? <>
          <ConversationHistory key={"history-" + selected.id} task={selected}/>
          <div className="conversation-current-turn" ref={turn}>
          <div className="user-message">{selected.prompt}</div>
          {selected.result && <Answer key={"answer-" + selected.id} text={selected.result}/>}
          <p className="muted" role="status">{tr(states[selected.state] ?? selected.state)}</p>
          {selected.error && <p className="error" role="alert">{tr(selected.error)}</p>}
          <div className="inline-actions">
            {active && writable && <button disabled={stopping} onClick={async () => {
              setStopping(true); setError("");
              try { select(await api<Task>("/tasks/" + selected.id + "/cancel", {})); await refresh(); }
              catch (e) { setError((e as Error).message); }
              finally { setStopping(false); }
            }}><Square size={15}/>{tr("Antwort stoppen")}</button>}
            {writable && selected.state === "completed" && selected.result && <LearnSolution key={"learn-" + selected.id} task={selected}/>}

          </div>
          <ToolActivity key={"tools-" + selected.id} task={selected}/>
          <TaskChanges key={"changes-" + selected.id} taskId={selected.id} writable={writable}/>
          {error && <p className="error" role="alert">{error}</p>}
          <div ref={latest}/>
          </div>
        </> : <Empty icon={MessageCircle} title={tr("Was möchtest du besprechen?")} text={tr("Stelle eine Frage oder knüpfe links an ein Gespräch an.")}/>}
        </div>
        </div>
        {newerBelow && <button className="conversation-latest" onClick={goToLatest} aria-label={tr("Zur neuesten Nachricht")}><ArrowDown size={16}/>{tr("Zur neuesten Nachricht")}</button>}
        </div>
        {writable && (!selected || selected.state === "completed") && <div className="conversation-composer">{children}</div>}
        {!writable && <p className="muted">{tr("Du hast hier Leserechte.")}</p>}
      </section>
      <aside className="conversation-context" aria-label={tr("Quellen und Ergebnis")}>
        <h2>{tr("Quellen und Ergebnis")}</h2>
        {selected ? <>
          {!!selected.attachments?.length && <section><h3>{tr("Verwendeter Kontext")}</h3>
            {selected.attachments.map((a, i) => <p key={i}>{a.title}<small>{tr("Version")} {a.revision} · {tr(a.mode === "copy" ? "Kopie" : "Verknüpfung")}</small></p>)}
          </section>}
          <MemorySources key={"sources-" + selected.id} task={selected}/>
          {selected.artifact_id && <><SaveToFiles key={selected.artifact_id} file={selected.artifact_id} writable={writable}/><a href={"/api/files/" + selected.artifact_id + "/content"}>{tr("Ergebnisdatei herunterladen")}</a></>}
          {!selected.attachments?.length && <p>{tr("Keine Materialien angeheftet. Du kannst Dateien und Notizen über „Kontext anhängen“ hinzufügen.")}</p>}
          {canCreate&&<button disabled={stopping} onClick={async()=>{setStopping(true);setError("");try{const entry=await api<{id:string}>("/code-library/from-task/"+selected.id,{});savedTool(entry.id);}catch(e){setError((e as Error).message);}finally{setStopping(false);}}}>{tr("Als Werkzeug speichern")}</button>}
          <button className="text-button" onClick={() => diagnose(selected)}>{tr("Ausführung prüfen")}</button>
        </> : <p>{tr("Quellen und Ergebnisse deines Gesprächs bleiben hier erreichbar.")}</p>}
      </aside>
    </div>
  </>;
}
