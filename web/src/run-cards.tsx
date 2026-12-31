// What a run of hers holds for her yes, on the page that shows the run: the cards of the conversation, not others.
import { useEffect, useRef, useState } from "react";
import { api, isWoken, waitsForPart, waitsForProvider, type Task } from "./api";
import { tr } from "./i18n";
import { TaskChanges } from "./proposals";
import { DECIDED, TaskSteps } from "./task-steps";
import { ToolApprovals } from "./tool-approval";

const over = (task: Task) => ["completed", "failed", "cancelled", "interrupted"].includes(task.state);

const endedBadly = (state: string) => state === "failed" || state === "interrupted";

/** The earlier runs that still hold something for her yes (`asks_before`). Read once per run: what she answers here
 *  stays in view with its way back. */
function useAsksBefore(task: Task) {
  const [runs, setRuns] = useState<{ id: string; state: string }[]>([]);
  useEffect(() => {
    let live = true;
    setRuns([]);
    if (task.parent_id || task.rerun_of) api<Task>("/tasks/" + task.id).then(full => { if (live) setRuns(full.asks_before ?? []); }, () => undefined);
    return () => { live = false; };
  }, [task.id]);
  return runs;
}

/** What earlier runs still hold for her yes, where she reads the run that goes on from them. A step that waits may move
 *  to that run (`acts.rs` `join_cards`), so their steps are read again with its state (`since`). */
function AskedBefore({ runs, writable, since }: { runs: { id: string; state: string }[]; writable: boolean; since: string }) {
  return <>{runs.map(run => <div className="earlier-run" key={run.id}>
    <p className="muted">{tr("Aus einem früheren Lauf")}</p>
    <TaskSteps task={run.id} state={run.state} since={since}><ToolApprovals task={run.id} writable={writable} ended={run.state!=="waiting_approval"}/></TaskSteps>
  </div>)}</>;
}

/** The steps of this run and what it asks her, after what earlier runs still ask. */
export function RunSteps({ task, writable }: { task: Task; writable: boolean }) {
  const before = useAsksBefore(task);
  // What became of the card of the turn before shows here, unless that card stands above.
  const from = before.some(run => run.id === task.parent_id) ? undefined : task.parent_id ?? undefined;
  return <>
    <AskedBefore runs={before} writable={writable} since={task.state}/>
    <TaskSteps key={"acts-" + task.id} task={task.id} from={from} begun={task.created} woken={isWoken(task)} since={String(task.revision)}
      state={task.waits_for_part ? "running" : waitsForProvider(task) ? "waiting_provider" : task.state}>
      {(task.state === "waiting_approval" && !waitsForPart(task) || endedBadly(task.state)) && <ToolApprovals key={task.id} task={task.id} since={task.revision} writable={writable} plans={task.infrastructure_plans} service={task.waits_for_service} ended={endedBadly(task.state)}/>}
    </TaskSteps>
  </>;
}

/** The steps, the questions and the proposed changes of a run of hers: for a page that shows one run of its own. */
export function RunCards({ task, writable, navigation, changed }: { task: Task; writable: boolean; navigation: boolean; changed?: () => void }) {
  return <>
    <RunSteps task={task} writable={writable}/>
    <TaskChanges key={task.id + task.state} taskId={task.id} writable={writable} navigation={navigation} changed={changed}/>
  </>;
}

/** Her yes to what a run held wakes the conversation (`wake::allowed`): `take` gets the turn that tells how it went,
 *  which also is the one the next question follows. She may have said it elsewhere before this run was shown (the
 *  address she kept, a link, the phone): a finished run asks as it is shown. */
export function useWoken(task: Task | null | undefined, take: (latest: Task) => void) {
  const shown = useRef(task?.id), taking = useRef(take);
  shown.current = task?.id;
  taking.current = take;
  useEffect(() => {
    const turn = task?.id, conversation = task?.conversation_id;
    if (!turn || !conversation) return;
    const follow = () => void api<Task>("/conversations/" + conversation).then(latest => {
      if (isWoken(latest) && latest.parent_id === turn && shown.current === turn) taking.current(latest);
    }, () => undefined);
    if (over(task)) follow();
    window.addEventListener(DECIDED, follow);
    return () => window.removeEventListener(DECIDED, follow);
  }, [task?.id, task?.conversation_id]);
}
