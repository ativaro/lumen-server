# Security boundaries

Lumen Server is self-hosted software: the operator runs it themselves. Its source code is public (AGPL-3.0-only), but it is not a public multi-tenant SaaS release. Do not advertise it as security-audited or universally production-ready.

Documentation reconciled with the published source on 24 October 2026. This is an implementation-boundary description, not evidence of a new external security audit, complete runtime retest, or installation on any particular server.

## Enforced boundaries

- HttpOnly/Secure/SameSite session cookies, origin checks on mutating browser API routes, per-session CSRF, Argon2 password hashes, login rate limits (per client address 100 attempts and per address and account 10 failed sign-ins in ten minutes; a complete sign-in clears the account count, a locked account stays locked until the window ends, also with the right password). Invitation tokens are hashed, expire and can be consumed once. The initial setup token is kept in the private server environment and compared directly; creating the first administrator closes the initial setup route. Optional TOTP rejects replayed time steps; recovery revokes sessions and devices.
- PostgreSQL RLS under a separate non-owner, non-bypass role governs resource access. Account-wide queries retain each resource's existing permissions; projects are collections, not a global access context. User activity, task generation, device capabilities and source rights are rechecked during AI execution. Historical migration text is not a description of the current Rust API or its authorization model.
- Pairing credentials are never model arguments. Bridge/MCP and backup credentials are distinct, hashed in the database and independently checked per request. A backup token cannot call MCP or read memories.
- The `memory` device capability exposes a read mirror of confirmed personal memories through `/bridge/sync`. The separate opt-in `memory_sync` capability replicates personal memories, revisions and deletion markers through `/bridge/memories` protocol 2, including unconfirmed entries. Its public identity is the account, not a storage selector. Synchronization does not grant AI consent: incoming content changes clear confirmation, and `confirmed` is not an accepted write parameter. Neither path automatically includes shared content or ordinary notes. Notification acknowledgement uses a separate per-device cursor.
- Files use server-generated UUID storage paths. User-supplied names are display metadata. Uploads are bounded, quota checked and original active documents are downloaded as attachments; inline previews are restricted and sandboxed.
- Provider secrets are encrypted at rest with a server-owned key. The server administrator controls that key and is inside the trust boundary. This is not end-to-end encryption of provider credentials or ordinary server notes.
- Restic encrypts backups before transport. The decryption key remains on the client. The backup proxy validates device ownership and a closed set of object paths; the backend is append-only and inaccessible from host ports.
- OpenCode starts with tools denied by default. Server-mediated Lumen tools validate typed arguments and current task, resource and device permissions. Native runs additionally allow the named Lumen Skill and an allowlisted task-bound MCP catalogue; the learner receives only its context and learning-submission tools. This does not grant arbitrary shell access, filesystem tools, plugin installation or plaintext credential retrieval. Vault actions use their separate explicit approval contract. Provider outputs and source contents are treated as data.
- AI retrieval requires current RLS access and note consent or memory confirmation/preferences. Implicit searches filter by the result's authorized readers before ranking/pagination; explicit incompatible sources are rejected. Source receipts are rechecked, including resource metadata and linked household files. A private conversation cannot automatically publish an edit to a note or memory with additional readers: it remains an exact manual preview with a publication notice. An unmarked preview whose destination audience expands later must be recreated before approval.
- Model responses render through React/ReactMarkdown without raw HTML or remote image embedding. Ordinary answers do not execute generated HTML/JavaScript. Explicitly created Code apps execute in separate opaque-origin sandboxed frames with a constrained message bridge; this is a distinct executable surface.

## Limits requiring further work before broader exposure

The independent diagnostic entry (`lumen-backend diagnostics`) is a separate Rust
process with an operator-generated 256-bit key, short-lived in-memory sessions,
host-only Secure cookies on HTTPS, strict Origin/CSRF checks and login limits.
It must have a different HTTPS origin and lifecycle from the ordinary app. It
does not initialize the ordinary app database or model engine. Optional runtime
observation needs only GET access to the two configured Kubernetes pods; no
exec, logs, cluster-wide discovery, Secret access or write permissions are needed.
An optional separate database connection executes only a fixed `SELECT 1`.
Reports expose fixed technical status codes rather than application records or
raw runtime logs. This implementation has no restart actuator; unknown work or
runtime state never authorizes a restart. See [the diagnostic contract](docs/diagnostics.md).

The optional Rust server updater is a separate privileged host component. Only it
receives the Docker socket; API, worker and Code containers do not. The API bridge
requires a server administrator and the existing CSRF checks. The updater accepts
a closed command set over a UID-restricted Unix socket, verifies signed and pinned
release cohorts, and checks that Compose resources belong to its installation.
A signed release also brings the installation's `compose.yaml` (services, commands,
mounts, privileges), taken from its pinned API image and run without inspecting its
content. Whoever holds the release signing key and controls the update channel can
therefore take over the host.
Its registry credentials, trust anchor, encryption key and transaction journal
are outside application data. The release signing key is never installed on the
server. A failed candidate restores a verified encrypted checkpoint before opening
access; after commitment it cannot silently overwrite new user data with a backup.
See [the operational contract](docs/server-updates.md). This Docker updater does
not claim authority over Helm or GitOps installations.

- API/worker hold privileged database credentials for identity/system work. RLS protects routed user operations, not a fully compromised backend process.
- Engine profiles are account-bound; native runs have separate temporary profiles and tokens. The launcher enforces Landlock/seccomp without an unrestricted fallback, but engines still share the host kernel and container UID. HTTPS is port-restricted, not destination-domain restricted, and older supported Landlock ABIs lack the ABI 10 UDP restrictions. These controls do not qualify arbitrary agent tools or mutually hostile tenants. See [engine boundaries](docs/engine-isolation.md).
- Device MCP authentication currently uses provisioned bearer credentials. General OAuth discovery/client registration and fine-grained per-tool capability consent are not implemented.
- Backup quotas are per repository. Host-wide monitoring and storage reservations still need operational setup. A trusted user can consume their permitted quota.
- Password reset requires a previously saved recovery code, or a link (once, one hour): made on the server itself with `lumen-backend password-link` (whoever can run it controls the installation anyway), or by an administrator in the browser. Whoever holds the link gets into that account, so an administrator can take over an account this way; the person is notified, and their sign-in log and the change log of the administration name who made it. An open link ends when the administrator who made it is locked, loses the role or sets a new password. No one sets or sees another person's password. See [Keeping access to your account](docs/account-access.md). Account-login passkeys, enterprise SSO and account-email delivery are not implemented. Local Vault unlocking supports WebAuthn PRF passkeys and opt-in device-bound biometric Keychain credentials on iOS. These do not replace server authentication. External security certification is not claimed.
- Account-wide server access does not authorize copying every accessible resource to a device. Sync capabilities, selected resource targets, revision/conflict handling and AI consent remain separate contracts. Removing global selection does not silently retarget old transfer queues or widen synchronization; see the [memory sync contract](docs/memory/sync.md).
- Network failure cannot retract data already sent to an explicitly configured model provider. Key changes do not undo earlier provider processing.

## Container package installer and server operation

Building from source with `./lumen install --build` needs no account (see the README). The installation command of the README
(`install.sh`) is the way to install a prebuilt container package without building: it needs no account or token. It asks
for administrator rights (`sudo`, or the `root` password through `su`), so read the script before you run it. It downloads the package over HTTPS and checks it against the
SHA-256 sum published beside it. That sum finds damaged or incomplete downloads; it comes from the same public place as the
package, so trust rests on that repository and on HTTPS. The script then installs curl, Docker and Compose from the system's
package sources if they are missing and starts the package, which pulls the images by immutable digest. The update service verifies
every later release by its Ed25519 signature before it installs anything. The installer does not qualify arbitrary host
kernels, ARM or rootless operation; before it installs anything large it refuses a processor without SSE4.2, fewer than two
cores and a kernel older than Linux 6.12.

The web service has no Docker socket. The older source-installation recovery
tool is not interchangeable with the source-free container package;
see [operation](deploy/README.md) before choosing a recovery path.

## Reporting and operations

Report a suspected vulnerability privately through GitHub: open the Security tab of this repository and choose "Report a vulnerability" (a private security advisory). Do not open a public issue for it, and do not place credentials, personal notes, `.env`, recovery codes or raw provider payloads in any issue. Logs intentionally retain error types and request/task identifiers rather than secrets/content. Keep PostgreSQL, uploads, encrypted backup volumes, the `service-keys` volume, CA material and `.env` in the administrator's own encrypted disaster-recovery plan. Losing the service key makes the corresponding delegated credentials unreadable. Include externally stored data through its own recovery plan. Test restores.
