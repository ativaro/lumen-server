# Lumen Vault: MCP session delegation

The Vault remains the credential source. `lumen_vault_mcp_propose` creates an
ordinary visible Vault consent request from published personal token metadata.
The model chooses a documented endpoint path; it never receives a token. Only
an explicit client button extracts that one entry from the unlocked KDBX worker.

A consent authorizes the server's normal MCP tools, including writes, for the
approving authentication session, at most one hour. Relocking the Vault does not
cancel this explicitly delegated session. Logout, device revocation, removal of
Vault access, a changed current Vault version/catalogue entry, explicit revoke,
expiry or API restart makes the connection unusable. Expired RAM entries are
removed even without a subsequent request. Python cannot guarantee zeroization
of every string copy. No whole-Vault key is sent to this connector.

Durable service configuration contains a Vault entry/version reference, public
origin and connection revision. The full saved MCP endpoint and Bearer are held
only in the API process RAM, never in OpenCode configuration/environment. A
purpose-, owner-, task/generation- and connection-revision-bound encrypted ticket
allows the worker host to relay through its existing task-local native port.
The engine sandbox gains no API port. The API independently validates the current
task, lease, personal audience, invoking device's tasks/services permissions,
approving session/device and current Vault reference before use. No transaction
is retained over proxy streaming. Only protocol headers cross this relay.

After consent, start a new ordinary turn to discover the connection's tools.
There is no automatic replay of the proposal task or an uncertain write.
Renewal creates a fresh one-use request for the same connection plus revision.
Revocation stops further connector work; it cannot undo an already accepted
remote mutation. Configuration authorization is not evidence of remote success.

This first Vault-reference mode supports personal Bearer tokens, HTTPS and MCP
Streamable HTTP. Legacy SSE endpoint discovery, shared Vault delegation, OAuth,
local stdio and automatic background unlock are excluded. Existing manually
configured MCP connections keep their previous supported transports and encrypted
configuration; they are not silently converted or copied from the Vault.

Authorization is polled every 0.5 seconds. A database-backed check has its own
five-second budget within the request's 120-second lifetime. No outbound request
starts before its initial check succeeds; streaming pauses during revalidation.
A stalled check returns 504 without automatically replaying the request.

Deployment: API and worker share the service-key volume. Kubernetes uses its
existing pod loopback. Compose sets `LUMEN_VAULT_CONNECTOR_URL=http://127.0.0.1:8090` on
the worker, which shares the API's network namespace; neither address is added to the engine sandbox. The API must remain
a single process for RAM grants; multiple API replicas need a dedicated isolated
connector rather than persisting these credentials or silently falling back.

This reduces plaintext files, credential duplication and model exposure. A fully
compromised API or host can still read/use active grants, and a malicious client
update can steal secrets on unlock. It is not protection from host-root access.

Rollback to a pre-reference server needs one preparatory step while ingress/jobs
are held: disable (do not delete) newly created `remote_mcp` configurations that
contain `vault_ref`, incrementing both encrypted and row revisions together.
Keep their encrypted reference rows and take a verified encrypted DB backup.
The older configuration reader can skip disabled rows but cannot use this new
mode. Do not restore an old full database merely to revert application code.
During initial release installation the existing ingress hold prevents new user
references before verification; synthetic Staging references are removed before
promotion. Native clients and existing stored MCP credentials are unchanged.

## Mobile conversation continuity

Mobile conversations use the same personal remote-MCP connections as the browser,
subject to the phone's current `tasks` and `services` grants. New mobile pairings
include `services`; the owner can opt out under Devices → Server data → Delegated
service connections. Existing devices retain their choices and can enable this
area there without signing in again. Enabling it never creates a service connection
or unlocks Vault. Vault connection proposals/status additionally need `vault_sync`.

A browser conversation continued on a phone binds the new turn to that phone.
It neither inherits the browser's authority nor loses tools when the phone has
the necessary grants. Device revocation, logout, expiry, and service opt-out are
checked during execution. Mobile cannot administer devices or stored MCP
credentials through this grant. Project conversations additionally require the
connection's explicit project selection, current project editing rights and the
device's `projects` grant. Changing the selection invalidates the existing Vault
session approval; renewing it retains the selected project IDs. Other project
members never inherit the connection. Code projects additionally require their
own explicit selection and a current durable Code task in build mode; plan mode
receives no remote services. Selected personal AI routines require explicit
background consent, their current routine revision and original device rights.
They stop service access when the Vault session expires; no automatic unlock or
renewal occurs. Renewing a connection retains all three context selections.
Learning and project-watcher restrictions are unchanged. Stored credentials use
the same credential-hiding transport in Code and routines, without placing their
endpoint paths or headers in an engine configuration.
