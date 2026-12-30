# Lumen Drive and desktop sync

Contract as of 2026-10-13; earlier runtime evidence is dated below. The server file app is called Lumen Drive; the native file manager
remains Lumen Files. Existing file routes and IDs stay unchanged. The current resource and sharing contract is in [Lumen Drive](files.md).
The original S-00–S-14 planning is not part of this source archive;
its old checkboxes would be no evidence of availability today.

## Current contract

In the connected account, Drive shows which files are accessible, based on the existing
resource shares. There is no selectable workspace and no
`/spaces` API. v3 cursors are bound to account, roles and device capabilities;
changes require a new inventory. Writing derives its target from the
specific folder or original. New root content belongs to personal storage.

After [deleting for good in the browser](files.md#deleting-files-for-good),
an old cursor requires a new inventory (HTTP 409). Events with the identifier
remain for removed versions and folders. An old
upload request must not create a deleted version again. This is not a
delete instruction to the local file manager.

After reloading everything, the desktop checks missing bound
versions and folders with a read-only `POST /bridge/drive/changes`. The JSON
contains `cursor`, `files` (version IDs) and `folders` (folder IDs), at most
256 identifiers in total per request. The response contains the cursor and only
deletions already confirmed in the personal account up to that point.
Only after all missing entries have been fully proven may the desktop
move the unchanged copy into the local history. A new cursor
or a missing entry alone is no evidence for that. If proof is
missing, a root folder has been removed or a transfer is uncertain, nothing is
discarded. [Use and older clients](files.md#what-happens-to-connected-folders).

The earlier Drive conversion of old bindings (`/bridge/drive/migrations/*`) and
the Mobile confirmation of old transfers (`/api/drive/uploads/{id}/review`,
`/adopt`) have been removed (2026-11-13); Desktop and Mobile no longer migrate anything.
A transfer whose identifier is still derived from an owner from before the ownership conversion
is not resumed: status, chunk, completion and begin
answer 409 “This older transfer cannot be resumed. Please
upload the file again.”; cancelling stays possible. Existing files, IDs and
shares stay unchanged; the table `drive_binding_receipts` is kept as
historical data without a reader.

## Historical baseline check and implementation (2026-10-06–07)

The following checkout paths, native Notes and project modules and installation tests
belong to the state at that time. Current Desktop Notes and projects open the
server apps; these historical synchronization modules are not a second
current product interface. Today’s Drive transport is separate from this.

### Sources at the time (S-00)

The desktop source used at the time was an earlier desktop prototype
(not in the repository; its own Git remote, checked baseline 1a4085b). `install.sh` takes over
`files/*.py`, styles, translations and QML. `lumen-distribution` contains older
modules and is not the source for this extension. `wissen_sync.py`,
`wissen_data.py`, `projects_data.py`, `lumen_connect.py`, `lumen_connect_gui.py`
match `~/.local/share/lumen/files` exactly by SHA-256.

Project assignment: native projects and server-side project collections have
stable IDs, materials, conversations and tasks. `/bridge/projects` paginates the
accessible projects; `/links` syncs material references with CAS and idempotent
retry. A project does not select a global data context. Local paths and
executions are not transferable resources; server executions are not
created as new local runs.

Knowledge already has UUID/revision sync and attachment opt-in. Checked with two
isolated installed CLI profiles against HTTPS: offline conflicts, retry,
deletion against change, restart and revocation of rights passed. Empty collections
have not been transferred so far and are a separate item to build.

The baseline of Drive at the time had one folder level, an upload limit of 64 MB and a list limit of 1000.
A complete folder sync therefore does not exist yet. Later use is
activated for a specific folder in the connected account; neither installation nor tests activate
personal content. Additional encryption stays opt-in; sync is not a backup.

## Repeatable check

- Server: `.venv/bin/pytest -q tests/test_note_sync.py tests/test_file_versions.py tests/test_projects.py` against a fresh test database.
- Native: in the desktop repository `files`, `QT_QPA_PLATFORM=offscreen python -m unittest test_wissen_sync test_projects -q`.
- Web: `npm --prefix web run build`.

Baseline check: 11 server tests and 20 native tests passed. The first attempt
hit a switched-off dev Postgres, then an outdated migration state of the
old test database. The successful check ran in a new throwaway database;
the production database and old test data were not changed. Local evidence:
`.runtime/sync-baseline-fresh.log`, `.runtime/sync-native-live.log`.

## Implementation of 7 October 2026

The following additions are implemented; the local runtime acceptance is
recorded separately. Personal data stays unconnected until activation.

- **Knowledge:** Empty collections are synced with the existing note service.
  Collections can be renamed and moved on the web and natively. A background
  refresh in the browser does not replace an unsaved draft.
- **Projects:** `/bridge/projects` uses the same domain operations and rights as
  the web interface. Native projects get an explicit server binding;
  your own new server projects appear automatically, shared ones only after selection.
  Title, notes, undertakings, tasks, dependencies, status and archive are
  synced. Material IDs are preserved; absolute local paths are not
  transferred. Server material is visible natively. Server executions are not
  copied as local runs; “Open on server” leads to the connected project.
- **Drive:** The folder hierarchy adds to the existing IDs. Old folders stay at
  the top level. Renaming or moving does not change any file family.
  Folders may only go to the trash when empty; files stay versioned.
- **Transport:** `/api/drive/inventory` and `/bridge/drive/inventory` paginate
  by stable file family. After the initial take, events follow from the cursor of the
  first page. `/bridge/drive/changes` uses the existing persistent
  events. Events and markers are not removed automatically. Invalid cursors
  force the client to take a new inventory; missing known objects are
  never interpreted as silent deletion.
- **Retries:** Upload identifiers are bound to device/account and the original internal ACL storage,
  including an immutable request fingerprint. The same request returns
  the same version; different content or an outdated revision is rejected.
- **Desktop:** Lumen Files → **Lumen Drive** shows Drive in the normal list/tile view of Lumen Files.
  Browse all shared files and folders, upload or download them or choose **Available
  offline**. The default suggestion is `~/Lumen Drive`. A local folder
  can be connected via **Sync with Lumen Drive …**. The preview names the
  server, the specific folder and the local location; activation happens once, explicitly.
- **Background:** The existing connector starts isolated, limited helpers
  for projects and Drive at most once per minute. Drive remembers errors
  with a growing pause before retrying. Not every device query starts a full scan;
  content is only hashed again when the file signature has changed. The app does not
  need to stay open for syncing.
- **Conflicts:** Both versions are kept; the choice is made natively.
  Replaced or removed local files are in `.lumen-drive/history` in the local
  folder, server versions in versions/trash. Recovery history is not
  cleaned up silently. Low local space stops further transfers.
- **Use/tools:** Server connection → **Synchronization** shows the
  existing scopes. `lumen_sync_status` only returns status and counts;
  `lumen_drive_folders`, `lumen_drive_create_folder` and `lumen_drive_edit`
  (which renames and moves folders) use the same server domain operations. Sync does not activate any AI content access.

### Deliberate limits

- One connected server account per connector profile, one existing notebook
  per Knowledge binding; no additional account management or second sync engine.
- No fixed 64 MiB file limit in the new transfer candidate; a set quota, a set storage budget and free space still apply. 10,000 local entries per connected root and 32
  folder levels. Active KDBX
  files belong to the Vault sync; symlinks and nested mounts are not
  followed. Overlapping known app or sync roots are rejected.
- Automatic sync stays opt-in; shared projects need a separate
  selection. Old clients stay usable and get the new interface only with
  the desktop update. Drive is allowed by the default pairing; the upgrade adds it once
  for existing active desktop pairings. A later deliberate withdrawal stays
  in effect. No automatic local folder bindings are set up by this.
- Additional encryption remains a setting of the existing storage target.
  The new transport neither turns it on nor off. Knowledge and projects are not
  end-to-end encrypted data sets.
- Explicit order management and native selection of new server material
  references are not built out yet; existing structure and references are kept.
  Existing server runs and schedules are still operated in the server.
- The separate 2 vCPU / 4 GiB VM acceptance including a full restore remains
  its own S-14 proof. Tests on this stronger host do not prove it.

### Evidence

Full server run: **212 passed, 10 skipped because they depend on the environment**. Native
regression: **60 passed**. Additionally, real native adapters against
ASGI/PostgreSQL: notes, projects and Drive; two profiles, changes in both
directions, archive/trash, conflicts, restore, lost upload response,
editing during download, symlink and vanished root. Also an
inventory of more than 1,000 files and a change during the paginated take.
Browser: Drive navigation DE/EN, late delivery of notes and protection of unsaved
drafts with synthetic API data. TypeScript/Vite build and Ruff passed.
These tests are to be distinguished from the following installed HTTPS acceptance.

### Local installation on 2026-10-07

Installed: API/worker `5de47f5`, web `e3b900f`, desktop `885975c`.
Before the upgrade, the existing encrypted recovery backup was created.
The original desktop files with before and after hashes are stored locally under
`~/.local/state/lumen/desktop-sync-20261007`; server rollback and hash evidence
under `.runtime/sync-release`. Both connector delivery locations were updated,
and the actual connection service was restarted and checked as active.

`scripts/check_note_sync_live.py` and `scripts/check_desktop_sync_live.py`
passed with installed native clients against HTTPS with a verified CA:
separate synthetic profiles, notes and projects in both directions,
Drive upload/download, web renaming, offline change and process restart.
The final Drive contract tests passed (3 tests). The installed
browser path shows the nested folders, the path and English texts;
the native Drive display and lifecycle were checked separately. The browser check
used an isolated test configuration; the CA check was done in the HTTPS test.
All temporary test accounts were removed. No personal data bindings
were activated and nothing was pushed to GitHub.

This is a local functional acceptance. The open S-05/S-13/S-14 items named above
remain open; in particular, this host does not replace a small VM,
and a created backup does not yet replace a full restore test.

### Drive right after pairing (2026-10-07)

Fix `23a0d72`: default pairings of the API allow Drive; migration 065 adds
it once to existing active desktop pairings. Limited devices without the
desktop capability and revoked connections stay unchanged. Deselecting
Drive later stays in effect; existing resource roles are still checked.
Web pairing already had Drive in its default selection, while the API default
and older existing pairings did not.

Desktop: Drive opens in the normal Files model with tabs, history, path bar,
search, copy/paste, drag and drop, new folders, renaming and trash.
The separate dialog remains for setting up synchronization and offline use,
with the server folder preselected. Opening downloads a local copy; automatically
writing back external edits still requires a deliberate offline
folder binding. Moving keeps the existing ACL/storage assignment; a
move into a folder with different shares is rejected.

10 server checks (Drive/rights/pairing), 16 native Files/Drive checks and an
installed HTTPS round trip including recursive native folder upload and download
passed. The existing personal pairing was checked for Drive access
read-only. No additional personal folder bindings.
