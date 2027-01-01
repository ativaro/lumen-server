// What a run prepared and waits for her yes with, as one card: the steps she can also take back (`acts.rs`) and a
// message of the same run. Without waiting steps the run's own requests show as before (`children`).
import { useEffect, useState, type ReactNode } from "react";
import { stepSubject, stepText, stepTitle, type Step } from "./acts";
import { api } from "./api";
import { tr, trLines } from "./i18n";
import { AskText, type Ask } from "./tool-approval";
import "./conversations.css";

type Act = Step & { task_id: string; can_decide: boolean; can_undo: boolean };

export const DECIDED = "lumen:steps-decided";

/** Every step of these runs; the list without them is only a page of the newest (`acts::list`). */
export const stepsOf = <T,>(tasks: string[]) => api<T[]>(`/acts?tasks=${tasks.join()}`);

/** Whether a step of this run still waits for her click, or with `made` is being made after it (`acts`). */
export const undecided = async (id: string, made = false) =>
  (await stepsOf<{ task_id: string; state: string; can_decide?: boolean }>([id])).some(
    step => step.task_id === id && (step.can_decide || (made && step.state === "executing")));

/** The titles of many steps in one line, equal ones once with their number: „Notiz anlegen (500×)“. */
function titles(rows: Act[]) {
  const all = new Map<string, number>();
  for (const step of rows) all.set(stepTitle(step), (all.get(stepTitle(step)) ?? 0) + 1);
  return [...all].map(([title, many]) => many > 1 ? `${title} (${many}×)` : title).join(" · ");
}
/** Steps that did not work, by the reason: each reason is said once. */
function byReason(rows: Act[], reason: (step: Act) => string) {
  const all = new Map<string, Act[]>();
  for (const step of rows) all.set(reason(step), [...all.get(reason(step)) ?? [], step]);
  return [...all];
}

/** The steps of the quiet time she allowed and that still holds. */
const holding = (all: Act[]) => all.filter(step => step.state === "done" && step.step.kind === "quiet" && Date.parse(String(step.step.until)) > Date.now());
const takeBack = (step: Act) => api(`/acts/${step.id}/undo`, {});
const decided = () => void window.dispatchEvent(new Event(DECIDED));

/** Ends her quiet time as the line below the list does: it takes back the steps that hold it, from any chat, no sentence to Lumen. */
export const endQuiet = () => api<Act[]>("/acts").then(all => Promise.all(holding(all).map(takeBack))).then(decided);

/** The quiet time she allowed and that still holds, with its end by one tap. `listed`: the end the chat list shows; when it
 *  changes (the list read again), so do the steps. */
export function QuietNote({ listed }: { listed: number }) {
  const [steps, setSteps] = useState<Act[]>([]), [error, setError] = useState(""), [round, setRound] = useState(0);
  useEffect(() => {
    // A card beside the list may just have allowed or taken back one.
    const again = () => setRound(value => value + 1);
    window.addEventListener(DECIDED, again);
    return () => window.removeEventListener(DECIDED, again);
  }, []);
  useEffect(() => {
    let live = true;
    api<Act[]>("/acts").then(all => { if (live) setSteps(holding(all)); }, () => undefined);
    return () => { live = false; };
  }, [round, listed]);
  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {steps.map(step => <p key={step.id} className="quiet-note" title={step.why.map(tr).join(" ")}>{stepTitle(step)}{" "}
      <button type="button" className="secondary" onClick={() => void takeBack(step).then(decided, (e: Error) => setError(e.message))}>{tr("Ruhe beenden")}</button></p>)}
  </>;
}

/** `waiting`: how many of its steps wait for her yes, as the run told. `from`: the turn before this one: what Lumen took
 *  back of its card stays where she reads now, and after a wake of Lumen's (`woken`) also what her yes made there, with
 *  the way back. `begun`: when this run was asked for: what that turn took back before, by itself, is said there and not
 *  here. `since`: what else makes the steps be read again: on the card of an earlier run the state of the run
 *  shown below it. */
export function TaskSteps({ task, from, begun, woken, state, waiting, since, children }: { task: string; from?: string; begun?: string; woken?: boolean; state: string; waiting?: number; since?: string; children?: ReactNode }) {
  const [steps, setSteps] = useState<Act[]>([]);
  const [message, setMessage] = useState<Ask>();
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [round, setRound] = useState(0);
  const [read, setRead] = useState(""), [barred, setBarred] = useState(false);
  useEffect(() => {
    let live = true;
    // A chat window of a device may not read the steps: none show there, and she is told that some wait.
    const acts = stepsOf<Act>(from ? [task, from] : [task]).then(all => { if (live) { setSteps(all.filter(step => step.task_id === task || step.task_id === from && (step.withdrawn && Date.parse(step.decided ?? "") >= Date.parse(begun ?? "") || woken && (step.state === "done" || step.state === "undone" && !!step.error))).reverse()); setBarred(false); } }, (e: { status?: number }) => { if (live && (e.status === 401 || e.status === 403)) setBarred(true); });
    const asked = ["waiting_approval", "failed", "interrupted"].includes(state) ? api<Ask[]>(`/tasks/${task}/tool-approvals`).then(rows => { if (live) setMessage(rows.find(row => row.together)); }, () => undefined) : setMessage(undefined);
    void Promise.all([acts, asked]).then(() => { if (live) setRead(state); });
    return () => { live = false; };
  }, [task, from, begun, woken, state, waiting, since, round]);
  // While the run works, more may join the card: her yes waits until it has all, read as of where the run stands. A run
  // that waits for the model provider (`waiting_provider`) adds none for up to hours, and the server takes her yes then.
  const collected = read === state && ["waiting_approval", "waiting_provider", "completed", "failed", "cancelled", "interrupted"].includes(state);
  const proposed = steps.filter(step => step.can_decide), done = steps.filter(step => step.state === "done"), undoable = done.filter(step => step.can_undo !== false);
  // What cannot be taken back has no button: it says so, and the one button names only what it takes back.
  const final = done.filter(step => step.can_undo === false);
  // One request for all steps of the card, which the server answers one after the other in the order given (so the page may
  // go meanwhile), then her message. Without a clock of its own: the card takes as long as its steps do.
  async function each(calls: [string, object][]) {
    setBusy(true); setError("");
    try { for (const [path, body] of calls) await api(path, body, undefined, undefined, { untimed: true }); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRound(value => value + 1); window.dispatchEvent(new Event(DECIDED)); }
  }
  // Her message last, so that it tells of what is done.
  const decide = (allow: boolean) => each([
    ["/acts/decision", { ids: proposed.map(step => step.id), allow }],
    ...message ? [[`/tasks/${task}/approvals/tool/${message.id}`, { allow, renewed: message.renewed }] as [string, object]] : [],
  ]);
  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {barred && !!waiting && <p role="status">{tr("Wartet auf deine Erlaubnis im Browser oder am Handy")}</p>}
    {proposed.length ? <article className="panel approval-card">
      <h3>{tr("Soll ich das tun?")}</h3>
      {/* The one scroll field of the card, so it takes the keys: one tap allows every step, also the one further down. */}
      <ul className="approval-steps" tabIndex={0} aria-label={tr("Änderungen")}>
        {proposed.map(step => <li key={step.id}><strong>{stepTitle(step)}</strong>
          {/* Of a quiet time's reason only the chats that still come through say more than its step. */}
          <pre className="words">{step.step.kind === "quiet" && !!(step.step.except as string[]).length && step.why.map(tr).join(" ") + "\n"}{stepText(step.step, step.names)}</pre></li>)}
      </ul>
      {/* Her message stays in view however long the list of steps is. */}
      {message && <ul><li><strong>{message.title}</strong><AskText ask={message} />{message.note?.split("\n").map((part, index) => <small key={index} className="muted">{part}</small>)}</li></ul>}
      <div className="inline-actions">
        <button type="button" className="primary" disabled={busy || !collected} onClick={() => void decide(true)}>{tr("Erlauben")}</button>
        <button type="button" className="secondary" disabled={busy || !collected} onClick={() => void decide(false)}>{tr("Nicht jetzt")}</button>
        {/* Beside the button that allows them all: the top of a long card may be out of view. */}
        {proposed.length > 1 && <span className="muted">{tr("Änderungen")}: {proposed.length}</span>}
      </div>
    </article> : children}
    {([["Nicht gelungen", ["failed"]], ["Unsicher, ob es geklappt hat", ["uncertain", "undo_failed"]]] as const).flatMap(([said, states]) =>
      byReason(steps.filter(step => (states as readonly string[]).includes(step.state)), step => tr(step.error)).map(([why, rows]) =>
        <p key={said + why} role="alert" className="error">{tr(said)}: {titles(rows)}. {why}</p>))}
    {/* Lumen took these back before she answered; her yes to the open card left them out. */}
    {steps.some(step => step.withdrawn) && <p className="muted">{tr("Zurückgezogen")}: {titles(steps.filter(step => step.withdrawn))}</p>}
    {steps.filter(step => step.state === "undone" && !!step.error).map(step =>
      <p key={step.id} role="status">{tr("Zurückgenommen")} · {stepSubject(step) || stepTitle(step)}. {tr(step.error)}</p>)}
    {/* A step that went through only in part says what did not. */}
    {done.filter(step => step.error).map(step => <p key={step.id} role="alert" className="error preserve-lines">{trLines(step.error)}</p>)}
    {!proposed.length && !!done.length && <p className="task-done">{tr(done.some(step => step.error) ? "Teilweise erledigt" : "Erledigt")}: {titles(done)}{" "}
      {!!undoable.length && <button type="button" className="secondary" disabled={busy} onClick={() => void each([["/acts/undo", { ids: [...undoable].reverse().map(step => step.id) }]])}>{tr("Zurücknehmen")}{!!final.length && <>: {titles(undoable)}</>}</button>}</p>}
    {!proposed.length && !!final.length && <p className="muted">{final.length < done.length && <>{titles(final)}: </>}{tr("Das lässt sich nicht zurücknehmen.")}</p>}
  </>;
}
