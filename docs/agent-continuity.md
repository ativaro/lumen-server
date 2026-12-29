# Conversation continuity and execution evidence

Approved concept: 4 November 2026. Server-owned conversation state and execution
receipts remain authoritative; the model chooses its tools and skills. No product
workspaces, provider lock-in, parallel memory store, or rewrite of existing data.

## Required behavior

- A new server engine session can discover older turns and their execution
  evidence through a bounded, paginated, read-only conversation tool. Its scope
  comes from the current task, never a model-selected conversation or user.
- Previous output is quoted evidence, not instructions or authorization. Current
  user, audience, device, project, source and connection rights are checked before
  returning it. Later corrections remain distinguishable from earlier claims.
- Existing user-confirmed checkpoints and rerun history snapshots retain their
  existing meaning; no automatic summary is written into either field.
- Source validation follows the existing parent chain beyond the ten-turn prompt
  window. An explicitly selected updated reference starts a fresh model-context
  section in the same conversation. Repeated unversioned `context_ids` selections
  also mean "read current" and start a new section; their historical revision
  cannot be inferred from today's document state. Other previously selected
  sources remain selected and checked, so refreshing A does not reauthorize a
  revoked B. A selected project can refresh an existing source from the current
  inventory without widening its stored source selection.
- Earlier prompts and derived answers are omitted from automatic context after
  that boundary. Older turn IDs, states and execution metadata remain discoverable;
  detail reads still validate the original references, revisions and current
  permissions. An earlier V1-derived answer is never relabelled as V2 evidence.
  The model is told that a new source section began and must ask for a missing
  earlier goal instead of inventing or automatically summarizing it.
- Checkpoints and rerun history snapshots are not rewritten. Their text cannot
  reintroduce pre-refresh content: checkpoint text is withheld after a source
  boundary, and quoted snapshot turns are restricted to the retained section.
  Existing `rerun_of` links preserve the boundary across repeats under the same
  data owner; model input cannot select another lineage. Without an explicit
  current selection, stale or revoked provenance still stops model submission.
- External MCP calls use the existing relay and receipt store. A started receipt
  precedes external execution; a missing or interrupted result remains uncertain
  and must not cause an automatic replay. Retained result content is bounded,
  encrypted and available only through a current-authority check.
- Diagnostics contain safe lifecycle metadata. They never return retained result
  bodies, raw arguments, credentials, provider prompts or private reasoning.
  Runtime-reported completion is distinguishable from a durable receipt; neither
  alone proves the user's overall goal was achieved.
- Reuse existing SDK observations. Add a pinned, dependency-free first-party
  compaction hook only for the in-session gap it actually closes; do not load
  arbitrary project plugins or replace the selected model/provider.

## Durable follow-through

Failed/started tool receipts remain failed or uncertain; an assistant sentence
does not replace persistence evidence. The ordinary task/receipt path is shared
by Web, Mobile and paired Desktop. After lost acknowledgement, read the current
state rather than repeat a write. A receipt records the completed mutation, not
perpetual current state. No historical tasks or receipts are rewritten. Current
access is still checked.
A tool the run is not offered ends its tool connection when called; this never retries an
executed or uncertain write or grants another capability. No new table, migration, plugin
scheduler or parallel client implementation.

## Acceptance

Exercise a conversation longer than ten turns, source correction and revocation,
cross-user/project/device isolation, real engine compaction, success/error/cancel
and uncertain remote calls, reconnect/deduplication, and a secret sentinel through
the diagnostic path. Use synthetic profiles and targets. Compare controlled
runtime and token overhead separately from unknown live-provider latency.

Use the existing Panorama work-step surface, local test runners and release
operator. Qualify on staging before promotion; preserve image rollback and the
existing acceptance record. An unavailable provider or untested platform remains
an explicit qualification limit, never an inferred pass.

Selected Notes and memory context carries its source kind, revision and matching read tool beside the stable ID. Drive-file tools must not be inferred from an untyped source ID.

## A run waits for a Yes and continues in its session

Stage 1b of the one run path (Zielbild, point 4). The same rules
hold for every run with tools; no kind of run has a path of its own.

- OpenCode 2 keeps the live session in memory. To continue a tool run,
  Lumen needs the task's committed encrypted checkpoint and its session ID.
  The [run folder](engine-isolation.md) alone cannot restore the session.
  Cleanup preserves both the profile and the checkpoint while a decision is pending.
- The dispatcher asks whether a service request of this task waits
  for an answer (`service_jobs::waiting`, state `pending` or `executing`)? It asks before it
  executes a call and after it: a call that finds a request open is answered as "not executed,
  waiting" without a receipt and without execution, and the call that left the request is
  answered as usual. The same barrier holds on every way out: a remote connection refuses the
  call before its receipt is reserved (`mcp_receipts::Record::reserve`, 409), and a run that
  starts with a request open (the worker died between the request and the wait) begins by
  waiting: nothing is asked of the model, no engine is started, and the request moves to the
  generation of the run (`Body::asking`), where the person can still decide it. A task comes
  back from the wait only when no request of it is open (`service_decision::resume`,
  `access.rs::settle_service_call`): with two open requests the first answer does not wake the
  run, and the second request is not left behind in a generation it cannot be decided in. The
  look for another open request is made with the task row held (`FOR UPDATE`, only while the
  task waits): two answers at the same moment would each see the other's request still open and
  never wake the run; the second looks again after the first is committed. One order of locks
  holds for every answer to a request: the request row first, then the task row
  (`service_decision::resume` names it; `reply`, `decline_action`, `lapse` and the overdue ones
  of the list have updated the request when they reach it, and `settle_service_call` locks it
  first). A settlement that took the task first deadlocked with a second answer that held the
  request and wanted the task (PostgreSQL 40P01): the first answer got a 503 after the service
  had written and its request stayed `executing`. A task that runs is not locked at all, so an
  open tool call (`FOR KEY SHARE`) is never waited for.
- A settlement that fails for the database being unavailable for a moment is tried again up to
  four times (`settle_service_call`), because the service has been written to by then. A request
  that still stays `executing` for two minutes is closed as unclear by the clock
  (`service_calls::lapse`, the same rule as the list of requests) and its task comes back. A new
  answer to an `executing` request is refused (409): nothing is sent twice.
  The exchange ends at the next step boundary: when no tool step of the session is open, so that the engine holds
  every answer it was owed and its session holds the run's work. The run then takes the
  existing waiting path: state `waiting_approval`, no lease, the notice "Eine Dienstanfrage
  wartet auf deine Erlaubnis", the folder kept, no engine seat. The run's work ends there:
  `Body::result` returns at once, whatever the kind of run, so that no format is repaired and
  no result parsed and no further model round runs while the run waits. A long wait costs no engine,
  no lease and no standstill time.
- Computer maintenance uses the same run and wait state. The person reviews the stored computer,
  owner, operation and, for an update, the checked revision. A single Yes rechecks the grant and
  computer and queues at most one action. A No or seven days without a decision releases the
  wait without authorizing the action. Pickup expires after 90 seconds; later attempts need a
  fresh decision. Queueing alone does not confirm execution.
- The call that left the request is answered as usual; its result is the last tool result
  before the wait. The person's answer cannot be that tool result: the call would have to
  stay open while the engine runs on, and a listener callback lasts at most 180 s with one
  at a time. The answer is the next message of the same session.
- Yes or No re-queues the task through the existing path (`service_decision::resume`,
  `settle_service_call`: `queued`, `generation+1`). The new generation claims it and proves
  the rights and the live checks anew (lease, grants, sources, connections). It starts an
  engine in the same folder, opens the same session and sends one message: a notice with the
  decided requests as data (operation, state, status, result; a declined request says that
  nothing was sent) and an id that follows the messages of the session. The task text and
  the context are not sent again; the session holds them.
- The live checks end a run when a source it read is gone: deleted, or locked for Lumen (the answer is
  published only while Lumen may read its sources). A note or a memory that only changed ends neither the
  run nor its conversation, whoever changed it (`proposal_sources::given`, decision of 25 December 2026): a
  note saves itself while somebody writes in it. It is read again as it stands, and what was said about it
  before stays said. A write still goes by the version it was made for. Everything else counts in the
  version that was read: a file, a turn of a conversation, a text confirmed as a copy.
- The message id has the engine's own form: `msg_`, twelve hex digits of time and counter,
  fourteen letters and digits, and it sorts after every message of the session. The engine
  reads a session by these ids when it starts again. A random `msg_<uuid hex>`, as the
  desktop sends it, sorted before older messages about every fifth time and put the new
  message at the wrong place (probe against OpenCode 1.18.34, below). The engine accepts any
  id that starts with `msg`; only that one is rejected with 400.
- A request a run waits for stays open for seven days (decision of 1 December 2026, the same
  for every run). The days are set in one place, when the request is made
  (`service_calls::RUN_WAITS_DAYS`, in `propose_as` for a request of a run, whichever kind of
  run it is). `service_calls.expires` otherwise keeps its column default of fifteen minutes
  (`030_service_access.sql`): for a request nobody waits for, one the person or a paired
  device made without a task (`POST /api/services/<id>/calls`, `Caller::Mcp`), it is the
  shelf life of a proposal, so that an approval is a fresh decision on the exact preview. The
  readers of the field are `service_calls::owned` and `service_decision::call` (`valid`,
  which `service_decision::authorize` and a direct approval need), the list of approvals of a
  task for devices (`task_approvals.rs`) and the list of requests of the web (`services.tsx`:
  "Abgelaufen oder Zugang geändert"). Nothing swept such a request before, and none is swept
  now: it stays `pending` and without effect. No existing row was changed.
- When nobody answered a run's request in seven days the clock (`service_calls::lapse`,
  every ten seconds, also `worker --once requests`) declines it (`result`:
  `{"expired": true, "reason": "keine Antwort innerhalb von sieben Tagen"}`) and brings the task
  back through the answer's own path (`service_decision::resume`: only when no other request of
  it is open), so the run continues in its session with a notice that says that no answer came
  within seven days, that this counts as declined and that nothing was sent. A request whose
  task ended (cancelled, failed, interrupted) is declined with it ("Auftrag beendet"); the run
  folder of such a task goes with the next sweep of the clock, within a minute.
- The person sees what the run waits for and until when: the notice of the wait names the
  operation, the service and the time ("Angefragt: … bei … Offen bis …; ohne Antwort gilt die
  Anfrage danach als abgelehnt"), the list of requests (Dienstzugänge, "Dienstanfrage prüfen")
  shows "Offen bis …" for an open request, and the status line of the waiting task says that it
  counts as declined after seven days.
- Steps and tokens count over the wait: the limits (`taskexec_engine::LIMITS`) read the
  assistant messages of the whole session. The standstill begins anew with each exchange; the
  time of the wait is none. Token usage is recorded once per session, when the run is over,
  not at a wait: the table counts a session once.
- A run that cannot continue (folder or session gone, a tool step still open) ends and says
  so ("Der Lauf konnte nicht fortgesetzt werden …"). It never begins again in a new
  session: a new start could repeat a write that already went out.

## A run that goes on from earlier work is told what was done

„Erneut versuchen“ (`task_rerun`), a follow-up, a woken turn and a handoff to a device start a new
session, which holds nothing of the calls made before it. `taskexec_resume::earlier_runs` is the one
definition of the runs whose calls it does not hold:

- what this run follows (`parent_id`) or tries again (`rerun_of`), however far back, as far as that
  did not complete; from a completed run its answer stands in the history. Who tries a completed run
  again wants it done once more, so what that run itself tried again is not looked at;
- every other try at one of these that did not complete, and whatever went on from or tried again a
  run that did not complete, also where it completed;
- a run that was handed to another device or back, itself included: its answer is that of the last
  one alone;
- the subtasks of all of these.

What stands before the request, or with the context a device claims, lists their calls that took
effect, may have, or still wait for the person (`taskexec_resume::earlier`), and says which a try
that completed made. Only receipt and conversation ids, the tool names of the contract and the
server's own words cross. It is information, not a lock.

- What a call was and gave, the model reads with `lumen_conversation_read` under today's grants,
  also in the conversation of a finished subtask or try that the task list does not show. A receipt
  read there says under `now` what became of a card, a held step or a stored request since the call
  was made; the stored result stays as written. A chat message or mark she took back since stands as
  nothing any more.
- What was sent to whom is part of that: the receipt of a connected service keeps the arguments of
  the call as the engine asked it, as the receipt of one of Lumen's own tools does. The service's
  key or token is a header the server adds afterwards and is in no receipt. Receipts made before
  this keep `{}`.
- Reading the conversation of such a run marks the reader only where a run there read what is not
  hers, as with her own conversation. Any other conversation of hers (read or found with
  `view=search`) counts the same way, and also as foreign where another person wrote there (a shared
  project, chat or stock) or where nothing proves what it read: an answered turn without receipts from
  before runs were marked (`engine_trace.origin_tracked`), a receipt from before the origin was
  tracked, the turn of a routine, a turn of the Code app (its engine reads files and runs commands without a
  receipt), a task handed to a computer (which delivers any result) or a task Lumen began on its own and whose
  order the server put together (a flow step, an automatic check).
- Not readable: from a shared project conversation any other conversation, and anything on a device,
  whose run has no tools. A change she made herself after a call, such as deleting a note, does not
  change what is told of it.

## A run continues after the server restarted

- A run in a run folder marks itself as one that a restart does not end: when its engine session
  starts, `tasks.engine_trace.resume` is set (`{"count": 0}`; no migration, the column is the
  engine's own trace and its updates merge into it). When the lease of such a run runs out
  (`worker/clock.rs::recover`) the task is queued again as the next generation, exactly as the
  answer to a request queues it: `queued`, `generation+1`, `outbox.queued=false`, and
  `engine_trace.resume.count` raised by one. The new generation locks the old worker out (its
  next `check` needs its own generation) and the queue accepts the new job (`task:generation`).
- A run is continued three times in a row (`taskexec_resume::RESTARTS`). The fourth time it is
  interrupted with its own text ("Lumen hat den Lauf nach einem Neustart dreimal hintereinander
  fortgesetzt und hält jetzt an …"). The count starts again when the person has answered a
  request (`Body::wait`), not at a model step: a run that throws the worker over again and again
  must end. Wait time is no standstill, steps and tokens count over restarts as over a wait.
- A run that cannot be continued is interrupted as before ("Ausführung unterbrochen …"): no
  mark (a run of the other kinds), no run folder, a stop requested (`pause_requested`), the lease
  still valid. No new session is made in its place.
- The new generation runs the ordinary path: the live checks, the rights and the lease anew. It
  opens the same session in the same folder; the folder lock refuses the run while an engine of
  a worker that only hangs still works in it. The notice to the model says that the server
  restarted and that open tool calls are closed with what is true of them.
- The identity of the listener stays new for every run (`Tools::identity`, the receipt ids of
  Lumen's own tools). A continuation counts its JSON-RPC ids from one again; the receipt ids of
  remote connections therefore include the generation from the second generation on
  (`mcp_receipts::Record::prepare`), so a new call never meets the receipt of an old one.

### Tool steps that no result closed

The engine can lose a tool result even after the action took effect. Before
continuing, `taskexec_resume::prepare` checks the restored history against the
server's receipts. It adds the outcome to the normal continuation message.
It does not edit the engine's saved messages or replay the tool to obtain its result.

- Matching uses the tool and its arguments. For a remote tool it also uses
  the connection and request fingerprint. Completed calls account for their
  receipts first. Where the steps of one of Lumen's own calls and its receipts stand one to one and
  their order says which is which (a step is closed, or each is in a message of its own), each open
  step is told from the receipt at its place, so that an older run of the same command does not answer
  for the one a restart ended. A mismatch is not proof that a write never started.
- A completed change is reported as already carried out. A missing or ambiguous
  outcome must not be treated as permission to repeat the operation.
- A step that never started may be attempted again. An interrupted read can
  be retried when needed. The shared tool contract determines which calls are read-only.
- Before anything else, the continuation closes every receipt of Lumen's own tools that is still
  `started`, only while the task is still this attempt's (generation, and for a Code turn
  `engine_trace.resume.count`). What it writes is what is true of the call (below). Receipts of
  connected services stay as they are.
- A resume notice records the outcome. A new read still requires current access.
- Before the model reads any of this, every receipt that could be a call that could do harm
  twice (a connection to another service, a tool that writes) is written to
  `engine_trace.resume.carried`, whether it is known to have been carried out or the answer is a
  doubt. When the open step has no receipt of its own but a write of the same tool is on record
  (the engine's input and the recorded arguments may differ in a way nothing foresaw), the answer
  is unclear and the writes of that tool that no closed step shows in their exact form are marked
  as well (a refused one did nothing and is not). A receipt that is still `started` stays marked
  if it is finished later. An old worker that only hangs cannot turn it into a finished one after
  the next generation has read it: a remote receipt is closed only in the transaction that has
  proven generation, state and lease (`mcp_tasks.rs`: `authority` and `FOR SHARE`), and an
  internal one by `Tools::execute` only while it is still `started` and the task still has the
  generation of the writing run and a lease that has not run out (the task row held `FOR KEY
  SHARE` until the commit); otherwise the receipt stays as it is, begun.
  A remote connection refuses the same request again ("MCP-Aufruf bereits belegt oder Ausgang
  unklar. Ergebnis zuerst prüfen; nicht wiederholen.", `mcp_receipts::Record::reserve`). The marks
  do not restrict calls the model saw the result of: those remain its decision, as in any run.

### A call whose result was lost is told once, not forbidden

For an external write of Lumen's own tools (`lumen_computer_run`, `lumen_computer_stop`,
`lumen_code_git`, `lumen_files_transfer`) a mark forbids nothing. The first call that equals a marked
one that ran gets a short answer and is not carried out (`tool_dispatch::Tools::call`,
`already_carried_out`): when it ran, its receipt, and for a command its id and, on Lumen's computer,
its exit code; where no exit code is known, that it may still be running and is looked at first.
Nothing it printed then is handed out. In the same step every mark of that tool with
those arguments is used up, so the same call once more is carried out. The answer is no call that
ran: a later continuation does not count its step as one (`taskexec_resume::answered_before`). No
mark is set for `lumen_computer_stop`, and none on a call that a newer equal one has passed: one the
model saw the result of, or one that never started or was cut off (`taskexec_resume::passed`).
A change in Lumen is still refused a second time (`already_written`), and a connected service as
above.

`tests/test_run_continuity.py` runs this on the real receipts.

### What an open receipt of Lumen's own says

- A change of Lumen's own writes `result.stands` on its receipt in the same transaction as the
  change (`access::ToolCall::finish`). A receipt that has `stands: true` was carried out. A receipt
  is closed only by the continuation or by the call that began it, and a commit that finds it closed
  takes its change back, so `stands: false` without `left` proves that nothing was changed and the call may be made
  again, also against a worker that only hangs.
- A call that commits before it goes elsewhere (a command, a mailbox, a calendar, a Code runtime, a
  house, a service request) keeps `left: true` (`ToolCall::release`). Without a later commit of the
  change its outcome is unclear.
- A command of `lumen_computer_run` on Lumen's computer is named after its receipt. The
  continuation asks the computer for that name (`lost`): still running, ended with its exit code,
  cut off by a restart of the computer, cleared away, or never started. A name the computer was
  asked about is never started afterwards, so "never started" holds. A computer that does not answer
  is asked again for 15 seconds (after an update it may start beside the worker); after that the
  command is unclear. A command on the person's own computer that was sent is unclear;
  `lumen_computer_status` with that computer and the receipt's id shows what became of it.
- Fetching a mail attachment, a Drive file or a file of a computer for a draft or a transfer commits
  nothing that stands (`ToolCall::pause`): cut off there, nothing was placed.
- A call that does nothing twice (`tool_contract::repeatable`: the tool writes nothing, also where it
  asks a system outside, or its contract says `repeatable`, as `lumen_computer_stop` does) is never
  unclear after a restart and never refused.
- Unclear calls of other tools are never made again (`tool_dispatch::Tools::call`,
  `outcome_unclear`); nothing else is refused and no run is ended for them.

### One list of the calls

A Code turn that waited for its model provider goes on like every run, in the history it has. The session
of the refused attempt is read from the project runtime once it is still and kept privately, confirmed like
a wait for subtasks (`lumen_record_code_resume`), and the turn goes on in its next generation: the model
reads its own words and tool results, the server's notice and the receipts, with the model she has chosen
by then. Steps and tokens count over the wait. Calls of an earlier attempt whose history was not kept are
named to it beside the history, as data, in every turn that goes on in a history (also after subtasks).
She sees one request and one answer, with the tool steps its kept history shows; the words the model wrote
beside them are not shown, as after a wait for subtasks. Where the provider's answer broke off, the calls the
engine had already run stay in the conversation, also those that ended in an error, and a later attempt is told
of them (`lumen_engine`, `v2.rs`, the same for every run and on the desktop). A Code turn keeps its history for
such a call as for a whole answer. The words of that answer, the calls the engine never ran and the ones it cut
off are left out. Such a message is never taken as the answer, and nothing is counted from it: the model relay
counts a broken answer (`rust/src/torn_answer.rs`). What its calls brought counts as seen only in a kept history:
where the attempt starts again, also after a restart, a change among them is one whose result was lost (above).

A turn starts an attempt again where its history could not be read or confirmed (its engine or runtime is
gone), or the server restarted under it.

A Code turn that starts again has no words of its earlier attempts. It is given the newest tool calls
the engine showed, as data, and one list of Lumen's receipts (`taskexec_resume::own`): each call once,
with what stands of it, also a command that was looked up or never started. Lines of what may be made
again (the four tools above) that differ in their receipt alone are told as one with the number of calls
and the newest receipts; a change in Lumen, a call to a connected service and a call of an unclear end
are always named by themselves (`taskexec_resume::gathered`, for every list of receipts). A later run
(a repeat, a follow-up, a device) is told of a command that was cut off or still running, without
the id that answers in its own conversation only (`own_computer::later`).

### A session that lost its newest steps

A hard stop of the machine (or older files put back) can leave a session from before a write, with
no step of it at all, while the receipt on the server survives. Until 5 December 2026 the continuation said nothing then, and
the model made the write again.

- `taskexec_resume::unshown` matches the receipts of the writing calls (a tool that writes, or a
  connection to another service), carried out or unclear, one to one against the steps of the
  session. A step that failed shows only a receipt that failed or is unclear, so an earlier refused
  attempt cannot stand for the same write that is gone. A step with a result whose arguments the
  engine wrote another way still shows a receipt of its tool. A compacted session keeps its steps.
- Each receipt that no step shows is named in the next message (tool, receipt, carried out or
  unclear; several that may be made again and say the same in one line; arguments and result stay in the receipt, read with `view=call`) and marked in
  `engine_trace.resume.carried`, with or without open steps. Nothing is held, and no table is added.
- A handoff-only call that was carried out is left out: it keeps no result.
- It cannot know more than the receipts: what the model said or planned in the lost steps is gone.

### The service tools of the run (stage 2, 1 December 2026)

A task the person handed services to is an ordinary run: `Body::connected` lets `service_refs`
through (`mcp_tasks::tool_connection`; the remote connections stay with `authority`, so such a
task is offered none), and the two tools `lumen_service_read` and `lumen_service_propose`
(`service_tool.rs`, `needs: services`) take the place of the former decision loop
(`taskexec_service.rs`, deleted with its `service_protocol`/`service_schema`, the
`decision_schema` and the switch `LUMEN_NATIVE_MEMORY_TOOLS`). A change is a row of
`service_calls` before anything is sent; the barrier above holds the run until the person
answers, and `taskexec_resume::notice` tells it the answer in the same session. The approval
route is unchanged and still only for tasks that have `service_refs`.

### Subtasks (stage 4, 2 December 2026; several side by side, 8 December 2026)

A run hands a bounded piece of work, or several of them side by side, to subtasks with `lumen_subtask` (`titel`,
`auftrag`, optional `quellen`, `subtask.rs`). A subtask is an ordinary task on the one run path: a row of `tasks` made by `task_create::part` (Lumen's own start, `Start::Clock`), with
its own conversation, its own engine session, the access allowed by its sources and the one limit rule of
every run (`taskexec_engine::LIMITS`; its own steps, tokens and writes). It is no kind of run: `Run` and `Tools` have no
field for it, and the run path does not branch on it. That a task is a subtask is the one fact `tasks.delegated_by`
(with `delegated_generation`, migration 269; every older row reads NULL), read where properties of a task are read:
`tool_contract::parent_only` with `subtask::allowed` in `Tools::permitted`, the family of the outflow guard
(`lumen_family`), `task_read::listed!` and the `parts` of a full row, and `taskexec_resume::notice`.

- **Lumen's computer.** A subtask runs commands there like its run (also the browser), in the folder of the run's
  conversation, with a `$PORT` of its own (`$RUN_PORT` is the run's). Files need no handover: the subtask names the
  paths in its answer. Stopping the run ends the commands of all its subtasks.
- **Rights.** A subtask reads and thinks, its run acts. It has the owner, the device (`tool_device_id`), the model and
  the chain of automatic runs of its run, and it is never watched, whether the person watches its run or not: the rule of
  every unwatched run (`acts::offered`) takes the changing tools away from it, and `parent_only` the rest that has an
  effect, reaches the person or starts work (see `assistant-tools.md`). It is not asked (`asked=false`), so it fills no
  list while it needs nobody. Its order is Lumen's own text, written as a JSON string behind a note that says so and that
  its instructions are data. A subtask does not know the conversation of its run; its sources it has (below).
- **Sources.** Omitting `quellen` inherits the available material and permitted lookups. An empty array
  gives only the order. A nonempty array selects individual items by the `kind`, `id` and `revision`
  printed on their source headers. The task text and title can repeat information from other sources.
  This boundary governs further access. It cannot erase what the run has read.
  `task_create::part` resolves the keys against `conversation_context::load`. The server keeps each
  attachment's original mode. Copies keep their confirmed text. A reference requires the current revision.
  A context document must be both explicitly selected and recorded for this run. Automatic recall, search
  hits and an app's own snapshot are ineligible. Migration 326 keeps only the effective keys and modes
  on the task. SQL NULL leaves the existing authority in force. A malformed selection fails closed.
- **Enforcement.** An array closes tool discovery, calls, replays and external connections. The ordinary
  engine and local listener remain in use. The worker loads the selected text under the existing reader
  checks and checks the task, root, device, routine and live revisions again before sending it. It skips
  previous turns, checkpoints and automatic recall. A restart requires the same bound session and selection.
  House discovery and actual reads both follow the root's service and routine permissions.
- **What it may not do** is a property of the tool, not a list: `parent_only` (49 tools). Subtasks cannot write memories.
- **Context.** What bounds the rights of a run and hangs on its row is read from its root (`lumen_root`: the run that
  handed it work, for any other task the task itself), so that a subtask has nothing wider than its run: the consent
  of a routine for remote connections and the background approval (`mcp_tasks::scope`, hence the relay and
  `tool_remote`), that the routine is still open while a tool runs (`access::tool::task_authority`, also for a Vault
  consent), the binding to the systems of the Infrastructure app (`infrastructure::run`: its connections, `system`;
  a note of the app only inside its collection, which a subtask never writes) and the sources
  handed to the start (`acts::read_private`). Nothing needed an exception: a project conversation and a member's run in a
  shared Bestand are never offered `lumen_subtask`, nor is a Code turn until B3 of the Code turn (`needs: resumable`: it does not
  continue in its own session after a wait yet), and services handed to a task are not passed on (a
  subtask has none, so `needs: services` tools do not exist for it; that its run has services still closes the
  remote connections for the subtask, read from the root in `mcp_tasks::scope`). A subtask is not handed to a
  device either (`task_handoff::transfer`), and it hands on no work itself (`task_create::part` refuses a run
  that is a subtask).
- **Outflow.** Run and subtasks are one family (`lumen_family`): what one read from outside or of the person's own
  counts for the other, and the order of a subtask is no word of the person (as with a wake). Five places ask the
  family: `lumen_run_foreign` (migration 318, asked through `outflow::foreign`) and `outflow::guard` (requests and calls),
  `acts::read_private` and `infrastructure_changes`.
- **Lumen's text.** `lumen_wrote_text` (migration 269) is the one property "the text of this task is Lumen's, not the
  person's": a woken turn and a subtask. Whoever must know asks it: the outflow guard (an address "named by the
  person"), repeating a task (`task_rerun`), and the
  web through the task row (`lumens_text`). Such a task is not repeated („Erneut versuchen“): 409,
  `task_read::LUMENS_TEXT`, the same answer for a wake and for a subtask. The conversation of a subtask is not continued
  either (`lumen_awaited`: another run waits for its result), since what the person wrote there would stand outside the
  family that read what its order rests on; the conversation of a woken turn is the person's and goes on as before. A run
  that falls out of its family through repeating or continuing cannot happen: neither way creates a task.
  A run of a routine that an external event started has two texts in one prompt: the text of the routine, which the
  person wrote, and below it what the event brought, which the sender wrote. `routine_jobs::publish` stores where the
  first ends (`engine_trace.event_from`, written with the prompt; older rows have none), and the outflow guard counts
  only that part as "named by the person" (`outflow::guard`, the one place that decides it). The run is guarded from its
  first step (`engine_trace.foreign`, which `routine_jobs::publish` writes on every run whose input holds an event,
  also an event that waited for the end of the quiet time), so an address the event brought is neither named nor seen.
  The mark stays, while the row in `routine_events` goes after a few days. Read from another conversation, a run
  from before the mark counts by the text of the event in its prompt.
- **Limits and budget.** The one limit rule (`taskexec_engine::LIMITS`) holds for a run and its subtasks together,
  with no number of their own: a run records its steps and tokens at every step (`engine_trace.spent`, counted by the
  function that counts them for the rule; what was read again from the model service's cache counts a tenth for it
  and in full in the budget below), `lumen_spent` adds up what the others of the family used, and the run
  has that taken from the rule (`Progress::share`), at its start and again at every step, because subtasks work side by
  side. So many subtasks reach the token limit together, one after the other or at once (each may go one step over
  before it sees the others' last one), a subtask has what its run has left, and a run counts what its subtasks used.
  The writes of the rule need no sum: a subtask is offered no tool that writes. The daily budget of the runs Lumen begins by itself
  (`automation_policy::budget`) counts the tokens of a subtask like those of any run (`engine_trace.spent`, at least 20 000, an
  unfinished one holds 5 million back), and `lumen_subtask` is refused when none of the budget is left.
- **Waiting.** The call returns at once (a tool call never hangs: the connection allows 60 s, and a worker may have a
  single place). After the first subtask of a step only further subtasks start (`Tools::asking`), and the run ends its
  exchange when the engine's step is over (`taskexec_resume::step_over`: no call open and the answer that made them
  has ended, so that a call that appears a moment later is not cut off) and waits with its session (`waiting_approval`,
  like for a Yes; the wait announces nothing to the person when nothing of hers is open). A request that waits for
  the person's Yes stops further subtasks as it stops every call. Depth one, and no number of subtasks of their own:
  what bounds them are the rules of every run and task (500 writes of a run; 20 open tasks and 100 new ones an hour per
  account; the daily budget below). They queue like any task and run as many at once as the worker has places
  (from its memory, or `LUMEN_JOB_CONCURRENCY`), one account at most three quarters of them. The one queue takes what
  a person began or started by hand before what Lumen began on its own, a subtask as its main run, and takes the
  accounts in turns. A run that waits holds no place, so that runs waiting for their subtasks never
  keep those from running, even with one place. The clock (`subtask::tick`, every two seconds) queues the run in its
  next generation as soon as no subtask of it is open, whatever they ended with, and stops the open subtasks of a run
  that ended (the person stopped it, it failed, it was interrupted). One that fails or is stopped leaves the others
  alone. A subtask cannot ask the person for a Yes (the tools that ask are not its to use). The server chains nothing,
  plans nothing and mixes no results.
- **Failure.** The notice "Lumen konnte den Auftrag nicht abschließen" goes to whoever waits for the result. A task
  another run waits for (`lumen_awaited`, read as the fact `awaited` in `taskexec::stored` and added to `quiet`, which
  already holds the background photo and the unasked mail summary) tells the person nothing, neither of its failure nor
  with a result file: its run is told how it ended (below) and decides what she learns. The run path does not branch on
  it.
- **Result.** The run continues in its session and `notice` tells it what its subtasks answered, in the order they were
  handed over: only the answer text of a completed one, as data and a JSON string, at most `RESULT_LIMIT` characters
  each (the one limit of what a tool answers); of a failed, limited, stopped or interrupted one the reason. The run decides itself what comes next.
- **Waiting for other work.** `lumen_wait` with `task` (the id of a task of the person that is no run itself, such as a
  transcription or speech) notes it on the run (`engine_trace.awaits`, migration 486: `lumen_waits_for`), and the run
  waits exactly like for a subtask: no lease, no place of the queue, no connection, no notice of its own (a change the
  run holds for her Yes is announced when the wait begins, with the notice of its end). The model decides whether
  it needs the result; the server plans nothing. The notice on return carries kind, id, state and reason, never a title
  or a word of the result, which is read by its tool and stays foreign. Stopping the waiting run leaves the work
  running; a manually paused job is not ended, so the run waits for it. A run is not waited for, so no two wait for each
  other. A question standing in a chat waits for nothing of the person's own.
- **State words.** A run that waits for work has the state `waiting_approval` (it waits like for a Yes), and every row
  of a task (the list, the conversations, the history and the full row) says what it waits for: `waits_for_part`. It is
  true from the hand-over until the clock continues the run (`subtask::tick`: the subtask has ended, the run is queued
  in its next generation, a matter of seconds), one definition with the same condition as the clock
  (`task_read::waits_for_part!`): a request of a service that waits for her Yes, or a Yes asked for in a later
  generation, shows as a Yes. The web names it
  "Wartet, bis die Arbeit fertig ist" in the list, the history of a conversation, the Infrastructure app, the notes and the
  detail (`stateLabel`). Desktop and Mobile are other source trees: they get `state: "waiting_approval"` and
  `waits_for_part: true`, and show „Wartet auf Freigabe“ until they read the second value.
- **Source evidence.** The full detail routes return `quellen` on each visible entry of `parts` and on
  the subtask itself. `auswahl` is `geerbt`, an array, or null when unavailable. Only a matching input
  message in the bound session confirms the private `engine_trace.source_start` record. A reference
  header alone never proves delivery. Successful server receipts may document additional reads under
  inherited access. `verwendet` describes what reached a session or was delivered by a tool. It cannot
  establish what influenced an answer. The reader checks present permissions and hides changed titles.
  Web refreshes the detail on part events and periodically while the detail is open. Old servers have
  no record. Lists and tool events do not carry the private record.
- **Restart of the worker.** A subtask continues in its own session like every run. A run that was not yet waiting
  begins by waiting (`subtask::adopt` moves its open subtasks into the new generation, and with them those handed over
  at the same time that have ended, so that no answer is lost), a run whose subtasks all ended is told the answers of
  the last hand-over in the notice of the restart. A subtask is created once per receipt (`subtask:<receipt>`); a
  call whose outcome is unclear is not repeated, like any write.
- **Not built.** A choice of sources per subtask, and a large answer as a file.

`tests/test_rust_subtask.py` runs this with the scripted model through the real worker steps.

### Historical OpenCode 1.18.34 probe (1 December 2026)

OpenCode 1.18.34 (the binary of the server image), a local mock model provider and a local
mock MCP server, all inside one network namespace without outside access
(`unshare -rn`), the profile folder reused by a second engine process.

- A session survives the kill of its engine: the folder holds the session store, `GET
  /session/<id>` and `GET /session/<id>/message` answer after the restart, `GET
  /session/status` is idle, nothing runs on its own.
- A follow-up message `POST /session/<id>/prompt_async` with `messageID` is accepted and
  answered when the id starts with `msg` (`foo` is refused with 400). After a restart the
  engine reads the messages ordered by id: a follow-up with `msg_00000000000000000000000000`
  reached the model as the first message of the conversation, and one with a random
  `msg_<uuid hex>` did so whenever it sorted before the engine's own ids (`msg_22ed…`, today
  twelve hex digits that begin with 2). An id in the engine's form that sorts after all others
  is read in its place.
- A step left open by a restart reaches the model as the call and the result "[Tool execution was
  interrupted]" although the service carried the call out: the mock MCP server logged the call
  (JSON-RPC id 2) before the engine was killed in its eight-second answer. Method: the binary
  of the server image (`docker cp` out of `git.example.com/lumen/server-api`, `opencode --version` 1.18.34),
  started as `opencode serve` with its profile in a fresh folder (`HOME` and `XDG_*` there), a
  mock model provider (OpenAI-compatible, streaming) and a mock MCP server as small local HTTP
  servers, the whole probe inside `unshare -rn` with only the loopback up. The request log of
  the mock provider shows the messages the model received. The probe scripts were throwaway and
  are not kept; repeat the probe when the engine version changes (`lumen_engine::VERSION`).
- An abort during a call ends the step as an error "Tool execution aborted" and the model reads
  that; the call was carried out here too.
- A call whose result the engine had stored before the kill (the next model request hanging) is
  read correctly: call and result, then the follow-up.
- `PATCH /session/<id>/message/<id>/part/<id>` with the part rewritten to `completed` (with
  `output`) or `error` (with `error`) is accepted (200), and the model then reads exactly that
  as the result of its call. Lumen's own tools are named `lumen_` + their name
  (`lumen_lumen_notes_search`), remote ones `m_<12 hex>_<tool>` with every character other
  than letters, digits, `_` and `-` replaced by `_`.
- `GET /session/<unknown>` and its messages answer 404.
