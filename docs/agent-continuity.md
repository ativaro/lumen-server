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
  window. Every distinct original reference revision remains checked; a later V2
  attachment cannot silently replace the authority for an earlier V1-derived
  answer. If an old reference changed or was revoked, continuation stops before
  model submission and asks for source review or a new conversation with current
  sources. Historical turns and reference snapshots are not rewritten. This can
  also reject a reference whose past consumption cannot be proven from retained
  evidence; the current runtime mode is not evidence of a past model's context.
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
