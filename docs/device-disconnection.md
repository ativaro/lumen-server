# Disconnecting a Lumen device connection

Extended on 2026-10-23. Delivery and acceptance are documented in the respective release record. Personal devices are not disconnected for tests.

## Operation

Under Devices → Connection, an overview of the consequences replaces the former
simple confirmation. It names the granted shares that this desktop loses:
synchronization, backups, server conversations/results, notifications, device
management and further services, as far as shared.

“Disconnect and keep data” revokes device and backup access. The device stays
visible under “Disconnected / orphaned”, also after reloading. Explicitly removed
devices stay hidden. Mere unreachability does not make a device orphaned. Server
tasks and server-side automations are not cancelled across the board.

The native connection dialog offers the same entry point. It fetches the preview
from the server and archives the previous connection settings only after the
server's confirmation. No confirmed answer means no claimed success. After a lost
response, repeating is safe; a connection profile that has changed in the
meantime is not disconnected. There is no silent local disconnect. Where the
server does not confirm (it does not answer, was installed anew or has another
certificate authority), the window offers **Disconnect on this desktop only**:
the same local steps without the server's answer. The device keeps its access on
the server until it is removed under Devices. Either way, the unsent messages and
drafts Chat & Meet keeps on this desktop are deleted, commands on this computer
are turned off and so is the use of its AI model.

## The certificate of the server

A server that issued its certificate itself puts the public root certificate into
the desktop link (`ca`). Lumen Desktop (1.2.0-280 or newer) verifies the server
with the system's certificates first. Only where those fail, it trusts the one
from the link, for this connection; nothing is added to the system or the
browser. The desktop's AI engine trusts it for other addresses too, as long as
the connection exists (`NODE_EXTRA_CA_CERTS`, inherited by the programs it
starts). After a change of the certificate authority, or to a public
certificate, disconnect and connect again with a new link. Other programs you
connect over MCP manage their own certificate trust.

## Reconnecting and removing

Under **Settings → Connections and devices → Devices**, “Restore connection” and
“Remove device” are available for desktop and mobile. “Add device” also offers
the previous entries for selection. Names are never merged automatically.

- Reconnecting requires the same confirmation on the desktop, or QR check number
  for mobile, as a new pairing. Until then, a previously active access stays
  valid.
- The owner explicitly selects the existing ID. Assignments, backups and shares
  are kept; desktop shares can be adjusted in the dialog. On completion, old keys
  or mobile sessions are replaced.
- Removing requires a confirmation, revokes access and hides the entry. Backups
  and account data are not deleted by this.
- Removed devices are not a reconnection target. If a backup deletion has
  already been requested, a new desktop identifier is required.

When a desktop is reconnected, the confirmation also replaces the second key of
the conversation (`devices.seat_hash`, [Lumen acts](acts.md)); only whoever
restores the connection this way gets it.

`POST /api/device-pairings` and `POST /api/auth/mobile` optionally accept
`target_device_id`. Migration `142_device_reconnect.sql` binds the short-lived
request to device and permission revision. Targets that belong to someone else,
are removed or have changed in the meantime are rejected. Outdated requests and
duplicate confirmations cannot create a further entry. Reconnecting adds nothing
to mobile QR links or desktop links; the target assignment lives exclusively on
the server.

Migration `143_mobile_push_device_binding.sql` aligns the push checks with the
binding `sessions.device_id`: the new QR request has its own `mobile_id`. Owner,
mobile sign-in, expiry, device revocation and current permission revision remain
required. General notices require `notifications`, Vault notices additionally
`vault_sync`. After reconnecting, push has to be explicitly registered again with
the new session; old sessions and push registrations are not carried over.

## Decision about the data

- **Keep:** existing device backups remain, the old device's access stays ended.
  The decision is stored.
- **Restore on another device:** existing read-only recovery share, limited to
  one hour. The backup key stays with the user.
- **Delete permanently:** separate selection with the exact device name. Only
  backups of this device are affected. Active recovery shares have to end first.
  The existing collector deletes the assigned objects; as long as storage is not
  reachable or the queue has not been worked off, “Deletion pending” stays
  visible. New backups or recovery shares are blocked.

Local original files, the local vault as well as notes, memory, projects, Drive
files and vaults in the account or project are kept. A device is not their sole
owner. Content is deleted in the respective specialist views, not across the
board through a device connection.

Provider limit: old REST targets run append-only. Here a binding deletion order
is stored and “Operator cleanup required” is shown. No success message is given
for a physical deletion that was not carried out. With S3 and file storage, the
cleanup uses existing adapters; operator snapshots, S3 version histories and
independent server backups are not deleted along with it. “Deleted” refers to the
active Lumen device backup data.

## Contract and checks

Migration `096_device_lifecycle.sql` adds the time of disconnection and the data
decision. For historical disconnections without evidence, no time is invented.
`GET /api/devices/{id}/disconnection` returns the preview only to the owner.
`POST /api/devices/{id}/backup-disposition` accepts `retain` or `delete`;
deleting requires `confirm_name`. `DELETE /api/devices/{id}` preserves the entry;
`remove=true` additionally withdraws all sessions and hides the entry. The device
row and its backup assignments are kept; the backup view still reads these
entries explicitly with `include_removed=true`. `GET /bridge/disconnect` checks
the current device rights; `POST /bridge/disconnect` ends only its own
connection. A revoked token can exclusively repeat this confirmation, not read
any data or change the retention.

Checks with isolated PostgreSQL, temporary file targets and a separate SeaweedFS
in the production image: owner limits, final token revocation, safe repetition,
check of existing data, recovery locks, late write attempts, collector
failure/restart, other backups and account data unchanged. In addition, a real
Restic backup/check/restore over HTTP.

Native Qt check: preview, cancel, lost response, repetition and protected
archiving with synthetic data. Browser: existing device regression as well as the
new flow in German/English at 360/768/1440 pixels, cancel, error and repetition,
preservation after reload, name confirmation, open deletion and REST operator
state. Web build and targeted Ruff check passed; existing large web bundles and
older compact Python formatting are not part of this change.

## Delivery

API and worker need the same migration/implementation; update web afterwards or
together. Only then deliver the native connector. The connector's sources in
`desktop/` and in the matching desktop checkout are mirrored to the desktop
checkout belonging to the release. This state of the document is no new evidence
of an installed connector. Parallel branding/settings/dashboard changes present in
the checkout do not automatically belong to this release. Before rollout, create
an isolated candidate from the released server state and this feature, check it on
staging and run the existing backup before the production migration.
