# Security boundaries

This private 0.1 build is intended for a trusted self-hosted deployment. It is not yet a public multi-tenant SaaS release. Do not advertise it as security-audited or universally production-ready.

## Enforced boundaries

- HttpOnly/Secure/SameSite session cookies, origin checks on mutating browser API routes, per-session CSRF, Argon2 password hashes, login rate limits. Invitation/setup tokens are hashed, limited and single-use. Optional TOTP rejects replayed time steps; recovery revokes sessions and devices.
- PostgreSQL RLS under a separate non-owner, non-bypass role governs workspace data. User activity and membership are rechecked during task execution. Private workspaces cannot be shared.
- Pairing credentials are never model arguments. Bridge/MCP and backup credentials are distinct, hashed in the database and independently checked per request. A backup token cannot call MCP or read memories.
- Only explicitly confirmed memories from the device owner's private workspace are mirrored. Ordinary notes and shared workspace contents are not automatically pushed to that device. Acknowledgement advances a per-device notification cursor only after local persistence.
- Files use server-generated UUID storage paths. User-supplied names are display metadata. Uploads are bounded, quota checked and original active documents are downloaded as attachments; inline previews are restricted and sandboxed.
- Provider secrets are encrypted at rest with a server-owned key. The server administrator controls that key and is inside the trust boundary. This is not end-to-end encryption of provider credentials or ordinary server notes.
- Restic encrypts backups before transport. The decryption key remains on the client. The backup proxy validates device ownership and a closed set of object paths; the backend is append-only and inaccessible from host ports.
- OpenCode tools are denied in this release. No arbitrary shell, filesystem write, plugin installation or secret-retrieval capability is exposed to a model. User context is explicitly scoped; provider outputs are treated as data.
- Model responses render through React/ReactMarkdown without raw HTML or remote image embedding. No generated HTML/JavaScript is executed.

## Limits requiring further work before broader exposure

- API/worker hold privileged database credentials for identity/system work. RLS protects routed user operations, not a fully compromised backend process.
- Engine profiles/processes are logically separated but share a container UID and writable data volume. Independent OS sandboxes, egress policy and capability-bound brokers are prerequisites before enabling arbitrary agent tools or serving mutually hostile tenants.
- Device MCP authentication currently uses provisioned bearer credentials. General OAuth discovery/client registration and fine-grained per-tool capability consent are not implemented.
- Backup quotas are per repository. Host-wide monitoring and storage reservations still need operational setup. A trusted user can consume their permitted quota.
- Password reset requires a previously saved recovery code. Passkeys, enterprise SSO, account-email delivery and external audit are not implemented.
- Desktop synchronization is currently a separate connector/cache, not an automatic modification of existing Lumen Desktop databases. The connector never executes pending natural-language tasks by itself.
- Network failure cannot retract data already sent to an explicitly configured model provider. Key changes do not undo earlier provider processing.

## Reporting and operations

Report privately to the maintainer; do not place credentials, personal notes, `.env`, recovery codes or raw provider payloads in public issues. Logs intentionally retain error types and request/task identifiers rather than secrets/content. Keep PostgreSQL, uploads, encrypted backup volumes, CA material and `.env` in the administrator's own encrypted disaster-recovery plan. Test restores.
