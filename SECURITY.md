# Security boundaries

This private 0.1 build is intended for a trusted self-hosted deployment. It is not yet a public multi-tenant SaaS release. Do not advertise it as security-audited or universally production-ready.

AI/account contracts below were checked against source on 13 October 2026. This document is not evidence that the combined candidate is installed or that a new external security audit has taken place.

## Enforced boundaries

- HttpOnly/Secure/SameSite session cookies, origin checks on mutating browser API routes, per-session CSRF, Argon2 password hashes, login rate limits. Invitation/setup tokens are hashed, limited and single-use. Optional TOTP rejects replayed time steps; recovery revokes sessions and devices.
- PostgreSQL RLS under a separate non-owner, non-bypass role governs resource access. Account-wide queries retain each resource's existing permissions; projects are collections, not a global access context. User activity, task generation, device capabilities and source rights are rechecked during AI execution. Historical SQL `workspaces`/`workspace_id` remain internal storage/ACL boundaries to preserve data and rights; they are not a model-selectable or user-selectable product context.
- Pairing credentials are never model arguments. Bridge/MCP and backup credentials are distinct, hashed in the database and independently checked per request. A backup token cannot call MCP or read memories.
- The `memory` device capability exposes a read mirror of confirmed personal memories through `/bridge/sync`. The separate opt-in `memory_sync` capability replicates personal memories, revisions and deletion markers through `/bridge/memories` protocol 2, including unconfirmed entries. Its public identity is the account, not a storage selector. Synchronization does not grant AI consent: incoming content changes clear confirmation, and `confirmed` is not an accepted write parameter. Neither path automatically includes shared content or ordinary notes. Notification acknowledgement uses a separate per-device cursor.
- Files use server-generated UUID storage paths. User-supplied names are display metadata. Uploads are bounded, quota checked and original active documents are downloaded as attachments; inline previews are restricted and sandboxed.
- Provider secrets are encrypted at rest with a server-owned key. The server administrator controls that key and is inside the trust boundary. This is not end-to-end encryption of provider credentials or ordinary server notes.
- Restic encrypts backups before transport. The decryption key remains on the client. The backup proxy validates device ownership and a closed set of object paths; the backend is append-only and inaccessible from host ports.
- OpenCode starts with tools denied by default. Server-mediated Lumen tools validate typed arguments and current task, resource and device permissions. Native runs additionally allow the named Lumen Skill and an allowlisted task-bound MCP catalogue; the learner receives only its context and learning-submission tools. This does not grant arbitrary shell access, filesystem tools, plugin installation or plaintext credential retrieval. Vault actions use their separate explicit approval contract. Provider outputs and source contents are treated as data.
- AI retrieval requires current RLS access and note consent or memory confirmation/preferences. Implicit searches filter by the result's authorized readers before ranking/pagination; explicit incompatible sources are rejected. Source receipts are rechecked, including resource metadata and linked household files. A private conversation cannot automatically publish an edit to a note or memory with additional readers: it remains an exact manual preview with a publication notice. An unmarked preview whose destination audience expands later must be recreated before approval.
- Model responses render through React/ReactMarkdown without raw HTML or remote image embedding. No generated HTML/JavaScript is executed.

## Limits requiring further work before broader exposure

- API/worker hold privileged database credentials for identity/system work. RLS protects routed user operations, not a fully compromised backend process.
- Engine profiles are account-bound; native runs have separate temporary profiles and tokens. The launcher enforces Landlock/seccomp without an unrestricted fallback, but engines still share the host kernel and container UID. HTTPS is port-restricted, not destination-domain restricted, and older supported Landlock ABIs lack the ABI 10 UDP restrictions. These controls do not qualify arbitrary agent tools or mutually hostile tenants. See [engine boundaries](docs/engine-isolation.md).
- Device MCP authentication currently uses provisioned bearer credentials. General OAuth discovery/client registration and fine-grained per-tool capability consent are not implemented.
- Backup quotas are per repository. Host-wide monitoring and storage reservations still need operational setup. A trusted user can consume their permitted quota.
- Password reset requires a previously saved recovery code. Passkeys, enterprise SSO, account-email delivery and external audit are not implemented.
- Account-wide server access does not authorize copying every accessible resource to a device. Sync capabilities, selected resource targets, revision/conflict handling and AI consent remain separate contracts. Removing global selection does not silently retarget old transfer queues or widen synchronization; see the [memory sync contract](docs/memory/sync.md).
- Network failure cannot retract data already sent to an explicitly configured model provider. Key changes do not undo earlier provider processing.

## Reporting and operations

Report privately to the maintainer; do not place credentials, personal notes, `.env`, recovery codes or raw provider payloads in public issues. Logs intentionally retain error types and request/task identifiers rather than secrets/content. Keep PostgreSQL, uploads, encrypted backup volumes, CA material and `.env` in the administrator's own encrypted disaster-recovery plan. Test restores.
