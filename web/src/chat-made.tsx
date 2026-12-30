// What Lumen did at a message she asked it about („Mach das“): everything a run of those does with her yes, as lines
// under that message, each with its way back where there is one. A step is a step of `acts` as the box of the run shows
// it; a message sent or a mark set is a card of the run (`runs[].cards`). Nothing is stored twice, so a yes or a
// „Zurücknehmen“ from anywhere shows here as well.
import { Fragment, useCallback, useEffect, useState } from "react";
import { stepSubject, stepTitle, type Step } from "./acts";
import { api } from "./api";
import type { Marked, Run } from "./chat-lumen";
import { tr, trLines } from "./i18n";
import { DECIDED, stepsOf } from "./task-steps";

export type Made = Step & { task_id: string };
/** One line: how it stands, what it says, and how to take it back while there is a way. */
export type Line = { id: string; state: string; what: string; created: string; why?: string; back?: () => unknown };

/** The ways back of what her yes did without a step: `unmark` takes back marks, `withdraw` gives the way to withdraw a message
 *  she sent (none where it is not in the open chat). */
export type Ways = { unmark: (marked: Marked[]) => void; withdraw: (message: string) => (() => void) | undefined; failed: (error: unknown) => void };

/** The lines of the runs she asked about a message, oldest first, for the message with this number. A session that cannot
 *  read the steps (`steps` is missing in its runs) has none. */
export function useMade(runs: Run[], { unmark, withdraw, failed }: Ways) {
  const [acts, setActs] = useState<Made[]>([]), [round, setRound] = useState(0);
  const tasks = runs.filter(run => run.about && run.steps).map(run => run.task);
  // The runs' own state moves when a step is allowed, taken back or has run: the steps are read again then.
  const moved = runs.map(run => `${run.task}${run.state}${run.steps ?? 0}${run.waiting ?? 0}`).join();
  useEffect(() => {
    const again = () => setRound(value => value + 1);
    window.addEventListener(DECIDED, again);
    return () => window.removeEventListener(DECIDED, again);
  }, []);
  useEffect(() => {
    let live = true;
    if (tasks.length) void stepsOf<Made>(tasks).then(all => { if (live) setActs(all.filter(act => tasks.includes(act.task_id)).reverse()); }, () => undefined);
    else setActs([]);
    return () => { live = false; };
  }, [moved, round]);
  return useCallback((seq: number): Line[] => {
    const mine = (task: string) => runs.find(run => run.task === task)?.about === seq;
    const steps = acts.filter(act => mine(act.task_id) && act.state !== "declined" && act.state !== "executing").map((act): Line => ({
      id: act.id, state: act.expired ? "expired" : act.state === "done" && act.error ? "partly" : act.state, created: act.created, what: [stepTitle(act), stepSubject(act)].filter(Boolean).join(" · "), why: act.state === "done" || act.state === "undone" ? act.error : undefined,
      back: act.state === "done" && act.can_undo !== false ? () => api(`/acts/${act.id}/undo`, {}).then(() => window.dispatchEvent(new Event(DECIDED)), failed) : undefined,
    }));
    // A card waiting for her yes is its question (already in her language); one she allowed says what it did (`effect.line`). A mark
    // is taken back by its own messages (not every mark of the run), a message sent by withdrawing it.
    const cards = runs.filter(run => run.about === seq).flatMap(run => (run.cards ?? []).flatMap((card): Line[] => {
      const line = card.effect?.line;
      if (!line && card.state !== "proposed") return [];
      const marks = run.marked?.filter(mark => card.effect?.marked?.includes(mark.message)) ?? [];
      return [{
        id: card.id, state: card.state, created: card.created,
        what: line ? [tr(line.what), line.subject].filter(Boolean).join(" · ") : (card.title ?? "").replace(/\?$/, ""),
        back: card.state !== "done" ? undefined : marks.length ? () => unmark(marks) : card.sent ? withdraw(card.sent.message) : undefined,
      }];
    }));
    return [...steps, ...cards].sort((a, b) => a.created.localeCompare(b.created));
  }, [runs, acts, unmark, withdraw, failed]);
}

const SAYS: Record<string, string> = {
  proposed: "Wartet auf deine Erlaubnis", expired: "Abgelaufen", done: "Erledigt", partly: "Teilweise erledigt", undone: "Zurückgenommen", failed: "Nicht gelungen", uncertain: "Unsicher, ob es geklappt hat", undo_failed: "Unsicher, ob es geklappt hat",
};

/** One line each: what Lumen did there, and „Zurücknehmen“ while it can be taken back. */
export function MadeSteps({ lines }: { lines: Line[] }) {
  return <>{lines.map(line => {
    // The kind says what Lumen did, the name which one: two lines of one kind are told apart, also after taking them back.
    const said = [`${tr(SAYS[line.state] ?? line.state)}: ${line.what}`, trLines(line.why)].filter(Boolean).join(". ");
    // What the step made leads from the message by its own chip (`chat_links`), beside this line.
    return <Fragment key={line.id}>
      <span data-state={line.state}>{said}</span>
      {line.back && <button type="button" aria-label={`${tr("Zurücknehmen")}: ${line.what}`} onClick={() => void line.back!()}>{tr("Zurücknehmen")}</button>}
    </Fragment>;
  })}</>;
}
