// "@Lumen" in a chat: the text of the task her page makes of her words, and how her own runs show among the messages.
// A run is an ordinary task; nobody else is shown it.
import { useEffect, useRef } from "react";
import { api, stateLabel } from "./api";
import { Answer } from "./answer";
import { openPage } from "./chat-links";
import { tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ToolApprovals } from "./tool-approval";
import "./conversations.css";

export type Run = {
  task: string; key: string; message: string | null; created: string; state: string; waits_for_part?: boolean;
  error?: string | null; result?: string | null; question?: string | null; sent?: boolean;
};

export const asksLumen = (text: string) => /(?<![\p{L}\p{N}_])@lumen(?![\p{L}\p{N}_-])/iu.test(text);
const fill = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
const where = /\n\n\([^\n]*\)$/;

/** The text of the task: her words, and under them, for her to see and Lumen to use, from where she asked. */
export function lumenPrompt(words: string, title: string, chat: string, alone: boolean, quoted?: number) {
  const from = [
    fill("Gefragt im Chat „{0}“ (Chat-Kennung {1}).", title, chat),
    quoted ? fill("Es geht um Nachricht Nummer {0}.", String(quoted)) : "",
    tr(alone ? "Die Antwort sehe nur ich." : "Alle dort sehen die Frage. Schick die Antwort als Nachricht in diesen Chat."),
  ];
  return `${words}\n\n(${from.filter(Boolean).join(" ")})`;
}

const works = (run: Run) => run.state === "queued" || run.state === "running";
/** Waiting or at work, also for a subtask: its box follows it. */
export const active = (run: Run) => !["completed", "failed", "cancelled", "interrupted"].includes(run.state);
/** Its answer stands in the chat as a message: the box has nothing more to say. */
export const settled = (run: Run) => !!run.message && run.state === "completed" && !!run.sent;

export function LumenRun({ run, newest, take, changed, failed }: {
  run: Run; newest: boolean; take?: (words: string) => void; changed?: () => void; failed?: (error: unknown) => void;
}) {
  const asks = run.state === "waiting_approval" && !run.waits_for_part;
  const question = run.question?.replace(where, "");
  const box = useRef<HTMLDetailsElement>(null);
  // What it holds arrives after it (the question for her Yes, the answer): whoever was at the end sees it come.
  useEffect(() => {
    const element = box.current;
    if (!newest || !element) return;
    let height = element.offsetHeight;
    const watch = new ResizeObserver(() => {
      const stream = element.parentElement!, grown = element.offsetHeight - height;
      height = element.offsetHeight;
      if (grown > 0 && stream.scrollHeight - stream.scrollTop - stream.clientHeight - grown < 80) element.scrollIntoView({ block: "nearest" });
    });
    watch.observe(element);
    return () => watch.disconnect();
  }, [newest]);
  // Older ones that are done fold away.
  return <details ref={box} className="ch-lumen" open={newest || active(run)}>
    <summary><LumenHalo active={works(run)} size={20} /><b>Lumen</b>{question && <span className="ch-lumenq">{question}</span>}<small>{tr("Das siehst nur du")}</small></summary>
    {question && <p className="ch-asked">{question}</p>}
    {works(run) && <p role="status">{tr("Lumen arbeitet …")}</p>}
    {asks && <ToolApprovals task={run.task} writable />}
    {run.result && <Answer text={run.result} headings={3} />}
    {!works(run) && !asks && !run.result && <p role="status">{run.error || tr(stateLabel(run))}</p>}
    {run.task && <div className="ch-lumenacts">
      {active(run) && <button type="button" className="ch-quiet" onClick={() => void api(`/tasks/${run.task}/cancel`, {}).then(changed, failed)}>{tr("Stoppen")}</button>}
      {run.result && take && <button type="button" className="secondary" onClick={() => take(run.result!)}>{tr("Übernehmen")}</button>}
      <button type="button" className="ch-quiet" onClick={() => openPage("conversations", { kind: "conversation", id: run.task })}>{tr("Gespräch öffnen")}</button>
    </div>}
  </details>;
}
