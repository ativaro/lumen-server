# Personal memory sync v2

A separate device contract with the response `protocol=2` and the opt-in capability `memory_sync`.
The capability `memory` allows current account-wide read access; it grants
neither a write permission nor an adoption permission.
The personal account is derived from the device key, never from
client parameters. There is no workspace selection; local project paths are excluded.

## Shared conversation context

`GET /bridge/memories/context?q=…` uses the normal server memory search,
confirmation and account settings. It returns at most six limited excerpts with
the original ID and revision and a version hash without content. Private content of other
accounts stays excluded by RLS. `POST /bridge/memories/context/validate`
checks this hash again, including current permissions and settings.
Correction, forgetting, revocation or an account change make old results invalid.

A paired desktop reads this set before each conversation step instead of
the periodic read mirror. It checks it again before sending and, if the set has
changed, starts a fresh engine session, so that withdrawn content
does not come back from old model messages. An unreachable server leads
to a visible message, not to a silent local substitute. Existing local
memories stay unchanged and, after a deliberate disconnect, usable locally.
Explicitly local tools stay reachable and described as such.
“Server memory” and context sources open the shared server editor.

Manual save and correction tasks use the existing server tools and
their exact approval preview. Automatic learning is a separate work package:
the paired read path does not start a second local learner. The voluntary
replication contract below remains for existing offline copies and open
receipts; it is not the conversation context and is not activated anew.

- `GET /bridge/memories?after=0`: at most 100 changed entries, `cursor`, `more`,
  `protocol=2`, `user_id` (no `workspace_id`). The cursor is the server event number;
  a cursor beyond the server state returns 409 instead of skipping changes.
- `GET /bridge/memories/{uuid}`: current version including deletion markers.
- `POST /bridge/memories/{uuid}`: `operation_id` (once per local change),
  expected `revision`, `title`, `body`, `deleted`, limited `metadata`.
  A repeated identical operation is acknowledged; a different payload with the same ID
  is rejected with 409. Response: `applied`, `replayed`, acknowledged `revision`, `memory`.
  On a version conflict, `applied=false` and the current version; no silent overwrite.

Stored v1 identities are purely transitional data: the client verifies
server, account and device and keeps existing scope keys, cursors and open
operations. The old internal storage ID does not become selectable and is not carried into new
public requests. An account change takes over no one else’s queue.

New synchronized entries are **not** automatically approved for AI on the server.
Content changes also withdraw the previous confirmation until reviewed again.
`confirmed` is an output field and not an accepted write parameter. Outdated
clients get no new write capability. Identical data means no new
permission. Deleted IDs stay deleted; deliberately taking one up again needs a new ID.

A deliberate forget wins against copies that come back. With a newer
server revision, the client first reads its current revision and then sends
the delete request again; it does not store the forgotten text again in the process.
Competing text changes are kept and excluded from AI use. Operations store only hash/IDs/
revision/result, no copies of content. Limits: 5000 IDs and 100000 operations per
account; no time-based deletion of receipts. No cloud embedding needed.

Desktop offers the voluntary sync in the existing memory profile,
a separate local AI approval and a comparison of both conflict versions. The
connector starts the limited sync in the background. Two real desktop
stores against the authenticated server API check lost confirmations,
offline changes, both conflict decisions, forgetting and account changes.
This remains a source and test state; learning parity and the installed end-to-end path are open.

## Restoring an older server state

A reset event cursor visibly stops the sync and temporarily locks the
server copies for AI context. “Compare everything” in the native
sync settings reads all IDs again. Missing local copies are
transferred again with the same ID; differing older versions are kept as
a conflict. Local deletion markers also win against older server revisions.
Receipts, unconfirmed operations and local data are kept.

Checked against real PostgreSQL/API instances with two desktop stores: both
a targeted row rollback and a complete `pg_dump` / `pg_restore --clean`
of the separate throwaway database. Newer local versions are kept as a conflict,
entries created after the backup are transferred again, forgotten
entries are deleted again. Production data and production backups were not
touched. Client tools are needed for this optional test. A
physical volume or WAL disaster recovery is not checked by this.

### Historical connection choices and categories (2026-10-08)

The native notebook pairing below describes the then-current client. Current
Desktop Notes uses the server app; these retained sync contracts do not create
a second native Notes editor. Personal memory sync remains a distinct opt-in.

New pairing requests preselect every supported capability. Both the browser and
Desktop confirmation can deselect capabilities; Desktop can only reduce the
requested set. Existing devices retain their settings. On new Desktop pairing,
selected notes and personal-memory sync are configured immediately. Projects,
Drive folders, vaults and backup plans still require their existing content/target
selection; selecting the capability does not invent a destination.

Knowledge offers About you, Corrections, Guides (kind `solution`; the desktop says
Solutions until its next version), Preferences, Facts and Decisions. Filters run before pagination. Memory kind travels in both directions;
correction metadata is negotiated with `memory_categories_v1` for older servers.
Replication still does not grant AI consent or copy private project memory into
the personal account. Learning/use preferences remain separate and user-specific.
