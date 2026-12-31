import { useRunningAnswer } from "./running-answer";
// "@Lumen" in a chat: the text of the task her page makes of her words, and how her own runs show among the messages.
// A run is an ordinary task; nobody else is shown it.
import { useEffect, useRef, type RefObject } from "react";
import { api, stateLabel, waitsForProvider, type Task, needsAI } from "./api";
import { useEngine } from "./engine-program";
import { Answer } from "./answer";
import { AgainButton, ConnectAI, Shortened, useRerun } from "./conversations";
import { Way } from "./chat-links";
import { tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ToolApprovals } from "./tool-approval";
import { TaskChanges } from "./proposals";
import { TaskSteps } from "./task-steps";
import "./conversations.css";

export type Marked = { chat: string; message: string };
export type Run = {
  task: string; key: string; message: string | null; /** The number of the message the question was about („Mach das“). */ about?: number | null; created: string; state: string; waits_for_part?: boolean; /** Of the run's own trace the server tells only whether it waits for the model provider. */ engine_trace?: Task["engine_trace"];
  error?: string | null; result?: string | null; /** The text of a run that did not complete: never an answer to take over. */ written?: string | null; question?: string | null; attachments?: string[] | null; sent?: boolean; steps?: number; /** Steps and changes that wait for her yes. */ waiting?: number;
  /** How many changes this run proposed, decided or not (`proposals.tsx`); missing where the session cannot read them. */ proposals?: number | null;
  /** Lumen continued its own answer after her yes (`wake::allowed`): the turn has no question of hers. */
  woken?: boolean;
  /** A run that works for this chat and that she never asked from here (a routine, a wake set elsewhere): the name
      of its routine, and `aside`, so that her next question does not go on from it. */
  job?: string | null; aside?: boolean;
  /** The conversation of this run went on after it. */
  followed?: boolean;
  /** The messages the yes of this run marked and that still carry that mark, each with its chat: not always the one
      the question stands in. */
  marked?: Marked[] | null;
  /** A step of this run, or of the one her permission continued into it, is done and was not taken back. */
  done?: boolean | null;
  /** Set where this run failed or was stopped and may be repeated from here („Erneut versuchen“); `retried`: it was,
      and the new one stands in its place. */
  revision?: number | null; retried?: boolean;
  /** While it waits: its revision, another one for each time it asks. */
  asked?: number | null;
  /** Set by the page, not the server: files of her question are still on their way into the Drive. */
  upload?: { progress?: string; stop?: () => void };
  /** The cards of this run that wait for her yes (their question) or that her yes carried out (a message sent, messages marked,
      a guest let in): `effect.line` says what was done; `effect.marked` are the messages it marked, `sent` the message it sent while it
      stands: the ways back. Missing in a session that cannot read her conversations. */
  cards?: { id: string; state: "proposed" | "done" | "undone"; created: string; title: string | null; sent?: { chat: string; message: string } | null;
    effect: { notice?: string; line?: { what: string; subject: string }; marked?: string[] } | null }[] | null;
};

export const asksLumen = (text: string) => /(?<![\p{L}\p{N}_])@lumen(?![\p{L}\p{N}_-])/iu.test(text);
const fill = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
const where = /\n\n\([^\n]*\)$/;

/** The text of the task: her words, and under them, for her to see and Lumen to use, from where she asked. */
export function lumenPrompt(words: string, title: string, chat: string, alone: boolean, quoted?: number, since?: number, meeting?: string, thread?: number | null) {
  const from = [
    fill("Gefragt im Chat „{0}“ (Chat-Kennung {1}).", title, chat),
    thread ? fill("Gefragt im Faden zu Nachricht Nummer {0}.", String(thread)) : "",
    quoted && quoted !== thread ? fill("Es geht um Nachricht Nummer {0}.", String(quoted)) : "",
    since ? fill("Neu sind für mich die Nachrichten ab Nummer {0}.", String(since)) : "",
    meeting === undefined ? "" : fill("In diesem Chat läuft gerade eine Besprechung{0}. Ihre Mitschrift sind die gesprochenen Zeilen (spoken) des Chats seit ihrem Beginn.", meeting ? fill(" (begonnen {0}, die Mitschrift läuft noch)", meeting) : ""),
    tr(alone ? "Die Antwort sehe nur ich." : "Alle dort sehen die Frage. Schick die Antwort als Nachricht in diesen Chat."),
  ];
  return `${words}\n\n(${from.filter(Boolean).join(" ")})`;
}

export function Asked({ words, names }: { words?: string | null; names?: string[] | null }) {
  return <>{words && <p className="ch-asked">{words}</p>}
    {!!names?.length && <p className="muted">{names.join(" · ")}</p>}</>;
}

const works = (run: Run) => run.state === "queued" || run.state === "running";
/** Waiting or at work, also for a subtask: its box follows it. */
export const active = (run: Run) => !["completed", "failed", "cancelled", "interrupted"].includes(run.state);
/** Something it prepared waits for her yes, also after it ended badly. */
const holds = (run: Run) => !!run.waiting || !!run.cards?.some(card => card.state === "proposed");
/** It waits for her yes, not for a part of itself that works. */
export const awaitsHer = (run: Run) => holds(run) || run.state === "waiting_approval" && !run.waits_for_part;
// What waited for her while this page was open stays in view after her yes: there she reads what came of it.
const waited = new Set<string>();
/** Whether something of the run waits for her yes, or did while this page is open. */
export const asksStill = (run: Run) => { if (holds(run)) waited.add(run.task); return waited.has(run.task); };
// Older boxes that showed words while their run went on: done, they stay as open as she reads them.
const readOn = new Set<string>();
/** Its answer stands in the chat as a message and nothing is hers to decide: the box has nothing more to say. */
export const settled = (run: Run) => !asksStill(run) && !run.proposals && !!run.message && run.state === "completed" && !!run.sent;

/** `turn`: one turn of the conversation in the panel; otherwise the folding box among the messages. */
export function LumenRun({ chat, run, newest, turn, again, answer, take, unmark, changed, failed }: {
  chat: string; run: Run; newest: boolean; turn?: boolean; /** Where „Erneut versuchen“ may stand. */ again?: boolean;
  /** Where a job may be answered. */ answer?: () => void;
  take?: (words: string) => void; unmark?: (marked: Marked[]) => void;
  changed?: () => void; failed?: (error: unknown) => void;
}) {
  const asks = run.state === "waiting_approval" && !run.waits_for_part;
  // A run that failed or was interrupted still holds what it prepared: her yes sends its message.
  const ended = run.state === "failed" || run.state === "interrupted";
  const said = run.result ?? run.written;
  const { result: text } = useRunningAnswer(run.steps == null ? "" : run.task, run.state, said);
  const words = text && <Answer text={text} headings={3} />;
  if (!newest && text && active(run)) readOn.add(run.task);
  const unfinished = words && !works(run) && !asks && run.state !== "completed";
  const approvals = (asks || ended && asksStill(run)) && <ToolApprovals task={run.task} since={run.asked} writable ended={ended} />;
  const engine = useEngine(run.state === "queued");
  const rerun = useRerun();
  const question = run.question?.replace(where, "");
  const box = useRef<HTMLElement>(null);
  // Observe the answer itself. A folded summary, the question above it, and a covered or hidden
  // window are not evidence that she saw the result.
  useEffect(() => {
    const element = box.current, { task, state } = run;
    if (!element || !task || !["completed", "failed", "interrupted", "waiting_approval"].includes(state)) return;
    // Of a run that did not get there, the words are not what she has to see, but that it failed or asks.
    const content = state === "completed" && element.querySelector(".answer") || element.querySelector('[role="status"]') || element;
    let reported = false;
    const observer = new IntersectionObserver(([entry]) => {
      if (reported || !entry.isIntersecting || document.visibilityState !== "visible" ||
          element instanceof HTMLDetailsElement && !element.open) return;
      const { left, top, width, height } = entry.intersectionRect;
      if (!width || !height || !content.contains(document.elementFromPoint(left + width / 2, top + height / 2))) return;
      reported = true;
      observer.disconnect();
      void api("/chats/" + chat + "/read", { shown: { task, state } }).catch(() => { reported = false; });
    });
    const check = () => {
      if (reported) return;
      observer.disconnect();
      observer.observe(content);
    };
    check();
    document.addEventListener("visibilitychange", check);
    element.addEventListener("toggle", check);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", check);
      element.removeEventListener("toggle", check);
    };
  }, [chat, run.task, run.state, said]);
  // What it holds arrives after it (the question for her Yes, its words, a picture). Whoever was at the end of the
  // column sees it come, or stays there where a newer one stands below; whoever was at the end of the chat stays there,
  // though others wrote below this box since. A box that grows wholly above the view moves nobody, and of one she opens
  // herself she sees the beginning. An older turn of the column is followed only while it writes: the card that comes
  // late to one that waits for her would take the column from it.
  const follows = newest || !!turn && works(run) && !awaitsHer(run);
  useEffect(() => {
    const element = box.current;
    if (!follows || !element) return;
    const folded = () => element instanceof HTMLDetailsElement && !element.open;
    let height = element.offsetHeight, shut = folded();
    const follow = () => {
      const stream = element.parentElement!, grown = element.offsetHeight - height, opened = shut;
      height = element.offsetHeight; shut = folded();
      if (grown <= 0 || stream.scrollHeight - stream.scrollTop - stream.clientHeight - grown >= 24) return;
      if (newest && (turn || opened)) element.scrollIntoView({ block: "nearest" });
      else if (element.getBoundingClientRect().bottom > stream.getBoundingClientRect().top) stream.scrollTop = stream.scrollHeight;
    };
    const watch = new ResizeObserver(follow);
    watch.observe(element);
    // The last words of an older turn come with the news that it is done, maybe before the observer has told of them.
    return () => { follow(); watch.disconnect(); };
  }, [follows, newest, turn]);
  const body = <>
    <Asked words={question} names={run.attachments} />
    {run.job ? <p className="muted">{fill("Auftrag „{0}“", run.job)}</p> : run.woken && <p className="muted">{tr("Automatisch fortgesetzt")}</p>}
    {run.upload ? <div className="ch-uploading">
      <progress className="ch-progress" max={100} value={parseInt(run.upload.progress ?? "0")} aria-label={tr("Hochladen")} />
      {/* The column is read aloud as it changes: the bar carries how far it is. */}
      <span aria-hidden="true">{run.upload.progress}</span>
      {run.upload.stop && <button type="button" className="secondary" onClick={run.upload.stop}>{tr("Abbrechen")}</button>}
    </div>
      : works(run) && <p role="status">{engine || tr(waitsForProvider(run) ? "Wartet auf das Modell" : "Lumen arbeitet …")}</p>}
    {/* Both the chat log and the private column announce changes. Put the answer in the
        live region just once, even when only the state changes with the last update. */}
    {active(run) && words && <div aria-live="off" aria-busy="true">{words}</div>}
    <div aria-live="polite" aria-atomic="true">{!active(run) && words}</div>
    {unfinished && <p role="status">{tr(stateLabel(run))}{run.error && run.error !== stateLabel(run) && " · " + tr(run.error)}</p>}
    {run.cards?.map(card => card.effect?.notice && <p role="status" key={card.id}>{card.effect.notice}</p>)}
    <Shortened task={run}/>
    {run.marked && unmark && <p className="ch-marked">{tr("Markiert.")} <button type="button" className="secondary" onClick={() => unmark(run.marked!)}>{tr("Zurücknehmen")}</button></p>}
    {run.steps ? <TaskSteps task={run.task} state={run.waits_for_part ? "running" : waitsForProvider(run) ? "waiting_provider" : run.state} waiting={run.waiting} since={String(run.asked)}>{approvals}</TaskSteps>
      : approvals}
    {!!run.proposals && <TaskChanges taskId={run.task} writable navigation={false} at={`${run.state} ${run.proposals} ${run.waiting}`} waiting={!run.steps && !!run.waiting} />}
    {/* A device with the right "chat" alone cannot read the steps: it learns only that some wait for her yes. */}
    {run.steps == null && !!run.waiting && <p role="status">{tr("Wartet auf deine Erlaubnis im Browser oder am Handy")}</p>}
    {/* A run that was repeated stands only for what it still asks. */}
    {!works(run) && !asks && !said && !run.steps && !run.waiting && !run.retried && <p role="status">{tr(run.error || stateLabel(run))}</p>}
    {needsAI(run) && !run.retried && <ConnectAI />}
    {/* In the Lumen column, at its last answer, as in the conversation page. */}
    {again && !!run.revision && <AgainButton run={() => rerun({ id: run.task, revision: run.revision! }).then(changed, failed)} />}
    {run.task && <div className="ch-lumenacts">
      {active(run) && <button type="button" className="ch-quiet" onClick={() => void api(`/tasks/${run.task}/cancel`, {}).then(changed, failed)}>{tr("Stoppen")}</button>}
      {answer && <button type="button" className="secondary" onClick={answer}>{tr("Antworten")}</button>}
      {/* Sent or done already, there is nothing to take over into the chat. */}
      {run.state === "completed" && run.result && take && !run.sent && !run.done && !run.cards?.some(card => card.state === "done") && <button type="button" className="secondary" onClick={() => take(run.result!.replace(/!\[([^\]]*)\]\(\/api\/[^)\s]*\)/g, "$1"))}>{tr("Übernehmen")}</button>}
      <Way card={{ kind: "conversation", id: run.task }} className="ch-quiet">{tr("Gespräch öffnen")}</Way>
    </div>}
  </>;
  if (turn) return <article ref={box} className="ch-turn">{body}</article>;
  // Older ones that are done fold away.
  return <details ref={box as RefObject<HTMLDetailsElement>} className="ch-lumen" open={newest || active(run) || asksStill(run) || readOn.has(run.task)}>
    <summary><LumenHalo active={works(run)} size={20} /><b>Lumen</b>{question && <span className="ch-lumenq">{question}</span>}<small>{tr("Das siehst nur du")}</small></summary>
    {body}
  </details>;
}
