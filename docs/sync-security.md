# Mobile sync and device permissions

Mobile QR and `/api/auth/mobile/password` sessions are bound to retained mobile
connections. Migration 103 binds existing QR sessions; browser sessions remain
browser sessions. The updated app enrols its own previously stored password login.
Older apps using generic browser password login need updating for device grants.
No mobile connection receives desktop execution or administration permissions.
Server routes default to deny unless mapped in `mobile_devices.py`; AI tools have
an explicit, separately tested mobile allowlist. Existing account, resource and content/AI consent checks still apply. Historical
`workspace_id` storage/ACL fields are compatibility data, not a selectable workspace. Revocation cannot erase already downloaded
bytes or remove information already present in conversation history.

Owners select whole data areas under Devices → Mobile → Server data. Disconnected
and expired mobile connections remain visible. Logging in again creates a new
connection. A revoke-only receipt can revoke its own old session without retaining
a reading credential on the phone; while offline, server revocation is pending.

The app stores notes and upload bodies atomically under protected, backup-excluded
Application Support, scoped by validated origin and account UUID. Sign-out retains
local drafts for that account. Drafts are not an offline copy of all server data.
At most 500 notes, 8 queued files and 64 MiB per file; storage errors are visible.
Transfers run while the app is active, after sign-in and on retry. No background
or silent upload guarantee. Uploads restart the immutable body after interruption;
this does not implement partial byte-range resumption.

Note operation IDs and fingerprints commit together with the document (migration
104). Same operation/payload acknowledges the current accessible document; changed
payload is a conflict. Concurrent revisions never silently overwrite. Receipts are
bounded at 50,000 per account and retained while their document exists. Mobile file
IDs are stable across re-login; concurrent identical uploads are serialized without
blocking the event loop. File storage keeps its existing immutable write/checksum
contract. Vault remains encrypted KDBX with explicit version reconciliation.

Release requires focused negative authorization tests, isolated database/storage
checks, native iOS build and designated staging simulators. Never use personal
production devices. Rollback must revoke/delete mobile-bound sessions before an
older API that lacks grants can be installed. Leave additive schemas and user data
in place; the updated mobile app refuses an old API rather than flushing its queue.
