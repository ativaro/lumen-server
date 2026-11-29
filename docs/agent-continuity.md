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

An observation proposal is a completed `assistant_tool_calls` proposal receipt,
not an active grant. An active follow-up is the existing owned `routines` row
with `watch_project`, `enabled`, its revision, selected sources, goal, timezone
and `next_review_at`. `next_run` is the scheduler's next probe, not a guarantee
that model work has completed. The person's one quiet time can move the effective review time.
A paused observation has `enabled=false`; completing a `routine_findings` item
does not pause its observation. Failed/started tool receipts remain failed or
uncertain; an assistant sentence does not replace persistence evidence.

The observation control tools can schedule or pause an existing grant. They
cannot create, enable, change sources or grant preparation permissions. Revision
CAS cancels publication by older evaluations. Source checks before the saved
time cannot erase that pending review; enqueue consumes it exactly once.
The ordinary task/receipt path is shared by Web, Mobile and paired Desktop.
After lost acknowledgement, read the existing observation rather than repeat a
write. A receipt records the completed mutation, not perpetual current state.
Timing-only control writes also commit an `observation.rescheduled` event with
the preparation's original revision. Existing notes/drafts and their operation
identities remain reusable across those revisions, even after lost acknowledgement.
A source, instruction, grant or activation edit starts a new revision boundary;
no historical tasks or receipts are rewritten. Current access is still checked.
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
