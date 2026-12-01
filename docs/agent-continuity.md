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
The structured decision loop advertises only its current tools. An unavailable
tool/service selection receives at most two non-executing correction rounds;
this never retries an executed or uncertain write or grants another capability.
No new table, migration, plugin scheduler or parallel client implementation.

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

Stage 1b of the one run path (`docs/lumen-agent/zielbild.md`, point 4). The same rules
hold for every run with tools; no kind of run has a path of its own.

- A run with tools works in a run folder (`docs/engine-isolation.md`) that holds its engine
  session. The folder and `tasks.engine_session` are what a run needs to continue. Both
  outlive the engine and the worker; the end of the run removes the folder.
- After every executed tool call the dispatcher asks what the decision loop asks: does a
  service request of this task wait for an answer (`service_jobs::waiting`, state `pending`
  or `executing`)? If so the run starts nothing new. A further tool call is answered as
  "not executed, waiting" without a receipt and without execution. The exchange ends at the
  next step boundary: when no tool step of the session is open, so that the engine holds
  every answer it was owed and its session holds the run's work. The run then takes the
  existing waiting path: state `waiting_approval`, no lease, the notice "Eine Dienstanfrage
  wartet auf deine Freigabe", the folder kept, no engine seat. A long wait costs no engine,
  no lease and no standstill time.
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
- The message id has the engine's own form: `msg_`, twelve hex digits of time and counter,
  fourteen letters and digits, and it sorts after every message of the session. The engine
  reads a session by these ids when it starts again. A random `msg_<uuid hex>`, as the
  desktop sends it, sorted before older messages about every fifth time and put the new
  message at the wrong place (probe against OpenCode 1.18.34, below). The engine accepts any
  id that starts with `msg`; only that one is rejected with 400.
- Steps and tokens count over the wait: the limits (`taskexec_engine::LIMITS`) read the
  assistant messages of the whole session. The standstill begins anew with each exchange; the
  time of the wait is none. Token usage is recorded once per session, when the run is over,
  not at a wait: the table counts a session once.
- A run that cannot continue (folder or session gone, a tool step still open) ends and says
  so ("Der Lauf konnte nicht fortgesetzt werden …"). It never begins again in a new
  session: a new start could repeat a write that already went out.

### Probe against the real engine (1 December 2026)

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

