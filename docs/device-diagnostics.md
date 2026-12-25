# Checking several personal desktops

Under **Devices → Multiple devices → Check desktops together**, select one or
more shared devices. In the device workspace, a click on a desktop shows its
details and latest readings; if the data is stale, a new snapshot is requested
once per visit. The **Refresh** button requests further readings.

Connector 1.4 queries CPU, RAM, disk and network rates without an additional
dialog. System queries are active by default at pairing (opt-out). Connections
from before this capability are switched over automatically at the first
inventory sync. The native switch **Lumen · Server connection → Automatic system
queries** or the capability **System queries without further prompts** on the web
turns the queries off. The local decision is bound to server and device
identifier and is stored explicitly; switching off while offline also stays in
effect across restarts. Existing version 1 shares stay valid, recognizable
earlier deactivations are not overwritten. The switch-over is serialized with the
local switch and happens only once, so that later server-side revocations of
rights are not reactivated. No shell commands, file contents, screen recordings
or additional administrator rights are granted by this.

Before the measurement and immediately before the transfer, the connector checks
local rights and current server rights. Accepting the result also checks
`system_read` again. A rejected or lost request opens no substitute dialog. The
existing native snapshot preview remains available exclusively for explicitly
manual calls; the connection service no longer uses it.

The overview shows each target status individually. Offline devices can answer
within five minutes; after that the request has expired. Failed and expired
targets can be explicitly selected or requested again. Targets that have already
completed are not run again by the retry button; rejected targets are not
repeated automatically either. Results are kept. When reopened, the last common
diagnosis is loaded from the existing request history (whose limit stays at 50
requests).

## Contract

- `POST /api/device-diagnostics`: `request_id` (UUID) and 1–20 distinct device UUIDs.
- `GET /api/device-diagnostics/{request_id}`: results exclusively of the owner.
- The same request ID and device selection return the same actions; a changed
  selection under the same ID results in 409. When a response is lost, the UI
  repeats the same receipt; a deliberate new request gets a new UUID.
- Before creation, all devices are checked in one transaction. A target that
  belongs to someone else, is revoked or is overfull discards the whole new
  request. Results already stored stay visible to the owner even after rights
  are withdrawn.
- Execution, expiry time, revisions and result checking use the existing
  `desktop_actions`. The native adapter still checks the device capability when
  fetching and confirming. Even a server administrator cannot address other
  people's devices with this endpoint.
- Migration 042 adds an optional batch ID including a uniqueness and type
  constraint. Old server versions tolerate this additive column; a rollback does
  not have to delete any diagnosis history. No new dependency or desktop
  installation needed.

Acceptance: API check with three synthetic desktops (success/error/offline),
repetition, changed selection, withdrawal of rights, another owner and atomic
abort. Browser check with lost response, targeted repetition, German/English and
390/768/1440 px. The native status preview remains the subject of the existing
HTTPS live test, which now additionally creates a diagnosis group.

Further existing device functions (versions, groups, delegated rights,
update/service actions and schedules) are described in
[device management](device-management.md). The diagnosis share alone grants no
such further powers.

Verification of the installed version: 19 affected API/connector/provider
regression tests passed; browser check including lost response and targeted
repetition passed. A real HTTPS group task with the native Qt status preview:
rejecting without transferring readings and agreeing with a limited snapshot,
the second offline target preserved in each case. Test accounts removed. API
source hash and delivered web bundle checked against the build. Migration 042
active locally; no personal device actions triggered during development.

## Versions and groups

The device overview shows the operating system, architecture and Lumen/connector
versions reported by the connector, with the time of the report. Unknown Lumen
versions stay marked as not reported. Supported actions are not a share; the
capability check still applies on every execution.

A diagnosis selection can be saved as a named device group and later loaded,
changed or removed. Groups belong to the account, contain at most 20 devices and
grant no rights. Revoked devices are not selected again. Existing clients
without an inventory report remain compatible.
