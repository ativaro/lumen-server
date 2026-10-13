import { useEffect, useRef, useState, type ReactNode } from "react";
import { MessageCircle, Plus, Square } from "lucide-react";
import { api, states, type Task } from "./api";
import { tr } from "./i18n";
import { PageTitle, Empty } from "./ui";
import { Answer, ConversationHistory, RecentConversations } from "./conversations";
import { MemorySources } from "./memory-sources";
import { ToolActivity } from "./tool-activity";
import { TaskChanges } from "./proposals";
import { SaveToFiles } from "./save-to-files";
import "./conversations.css";
import { LearnSolution } from "./learn-solution";

export function isConversation(task: Task) {
  return task.kind === "assistant" && !task.project_item_id && !task.routine_id && !task.watch_snapshot;
}

export function ConversationPage({ workspace, selected, select, diagnose, writable, refresh, children }: {
  workspace: string;
  selected: Task | null;
  select: (task: Task | null) => void;
  diagnose: (task: Task) => void;
  writable: boolean;
  refresh: () => Promise<void>;
  children: ReactNode;
}) {
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState("");
  const transcript = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  useEffect(() => {
    setError("");
    follow.current = true;
    const view = transcript.current;
    if (!view || !content.current) return;
    const scroll = () => { if (follow.current) view.scrollTop = view.scrollHeight; };
    scroll();
    const observer = new ResizeObserver(scroll);
    observer.observe(content.current);
    return () => observer.disconnect();
  }, [selected?.id]);
  const active = selected && !["completed", "failed", "cancelled", "interrupted"].includes(selected.state);
  return <>
    <PageTitle eyebrow={tr("DEIN GESPRÄCH MIT LUMEN")} title={tr("Gespräche")}>
      <button onClick={() => select(null)} disabled={!writable}><Plus size={17}/>{tr("Neues Gespräch")}</button>
    </PageTitle>
    <div className="conversation-layout">
      <aside className="conversation-sidebar">
        <RecentConversations key={workspace} workspace={workspace} open={select} selectedId={selected?.id} selectedConversationId={selected?.conversation_id}/>
      </aside>
      <section className="conversation-main" aria-label={tr("Gespräch")}>
        <h2 className="conversation-title">{selected?.conversation_title ?? selected?.title ?? tr("Neues Gespräch")}</h2>
        <div className="conversation-transcript" ref={transcript} tabIndex={0} aria-label={tr("Gesprächsverlauf")}
          onScroll={e => { const view = e.currentTarget; follow.current = view.scrollHeight - view.clientHeight - view.scrollTop < 48; }}>
        <div ref={content}>
        {selected ? <>
          <ConversationHistory key={"history-" + selected.id} task={selected}/>
          <div className="user-message">{selected.prompt}</div>
          {!!selected.attachments?.length && <details>
            <summary>{tr("Verwendeter Kontext")}</summary>
            {selected.attachments.map((a, i) => <p key={i}>{a.title} · {tr(a.mode === "copy" ? "Kopie" : "Verknüpfung")} · {tr("Version")} {a.revision}</p>)}
          </details>}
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
            <button className="text-button" onClick={() => diagnose(selected)}>{tr("Ausführung prüfen")}</button>
            {writable && selected.state === "completed" && selected.result && <LearnSolution key={"learn-" + selected.id} task={selected}/>}
            {selected.artifact_id && <>
              <SaveToFiles key={selected.artifact_id} file={selected.artifact_id} writable={writable}/>
              <a href={"/api/files/" + selected.artifact_id + "/content"}>{tr("Ergebnisdatei herunterladen")}</a>
            </>}
          </div>
          <ToolActivity key={"tools-" + selected.id} task={selected}/>
          <MemorySources key={"sources-" + selected.id} task={selected}/>
          <TaskChanges key={"changes-" + selected.id} taskId={selected.id} writable={writable}/>
        </> : <Empty icon={MessageCircle} title={tr("Was möchtest du besprechen?")} text={tr("Stelle eine Frage oder knüpfe links an ein Gespräch an.")}/>}
        {error && <p className="error" role="alert">{error}</p>}
        </div>
        </div>
        {writable && (!selected || selected.state === "completed") && <div className="conversation-composer">{children}</div>}
        {!writable && <p className="muted">{tr("Du hast hier Leserechte.")}</p>}
      </section>
    </div>
  </>;
}
