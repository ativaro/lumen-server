# Note sync and today’s Notes app

**Current way of use:** Lumen Desktop opens Lumen Notes as a server app with an
account-bound session. Notes, collections and editor are provided directly by the
server; this does not install a second native Notes editor or offline
mode. See [Notes](notes.md) and [account/project model](account-resources.md).

The bridge endpoints documented here are kept for compatibility with already
existing local notebooks and older clients. The earlier “Sync now” dialog
is not an instruction for a new current desktop installation.
Existing local data, checkpoints, attachments and rights must not be
deleted or automatically reassigned during a conversion. Taking over historical
local note versions is not guaranteed by the current server app entry.

## Historical native client and sync contract (2026-10-06–07)

In the server, [Lumen Notes](notes.md) shows the synced folders as collections.
AI approvals are separate from this: synchronizing alone does not yet give Lumen
access to them as task context. The server approval is set there per note;
local desktop approvals are not taken over automatically.

The sync needs the device capability `notes`, a valid account connection
and an assigned local notebook. New content belongs to the account;
existing shared resources keep their rights. Linked attachments
are transferred only according to their separate approval. Memory and
files outside the notebook stay separate.

Contract: a stable UUID per Markdown note, local checkpoints per server identity and
note folder, conditional writing against the last confirmed server revision.
The server also delivers deletion markers. A lost confirmation must neither create
a second note nor raise the revision for identical content.

With edits on both sides, the local version is kept as a visible conflict
note, then the server version is taken over. Deletion against change
keeps the changed version. Local write and delete operations use the
existing hash check, history and atomic file replacement. Missing or unreachable
folders, incomplete scans and revocation of rights lead to an abort, not to
interpreting them as deleted notes. Revocation of rights deletes no local copies.

Automation: through the existing desktop connection service, also with Notes
closed; with Notes open, additionally while the editor is idle, at regular intervals; manual trigger in the same dialog. Offline changes
are synced at the next successful pass. Lumen Notes manages the actual activation for the respective connection;
installation and tests must not use personal notebooks as test data. Backups remain an independent protection.

Acceptance with synthetic note folders: two devices, server web changes,
offline changes, edit against edit/deletion, lost response,
restart, local editing during a network request, another account, missing
capability/revocation, folder and symlink protection and an unchanged local draft.

## Use and limits

1. Pair the desktop as before. In the server, under **Devices → Manage capabilities**,
   explicitly allow **Synchronize notes**.
2. In **Lumen Notes**, check the server connection, the account and the assigned
   personal notebook.
3. Use **Sync now** or the background sync every 60 seconds.
   New desktop notes take over the relative server path; older notes without a path are in **Server**.
   Parallel local versions appear there as **Conflict · …**.

A local note folder corresponds to exactly one server area. The background service
uses the note folder that was last explicitly activated for it; several parallel
background notebooks are not planned yet. Tags outside the Markdown
text and real-time editing are not replicated. Without the attachment opt-in,
relative images can be missing on the second device; activating it later downloads
the canonical attachments. No E2EE: the server stores text in the access-protected area.
TLS protects the transfer. This is not a vault and does not replace a backup.

At most 5000 server notes including deletion markers; titles up to 200 and contents
up to 200,000 characters. Existing local scan limits are kept. One pass
runs for at most 60 seconds; already confirmed steps stay stored and
the next pass continues from the checkpoints. After renewed explicit activation in the server sync, the automation also works
with Knowledge closed. Existing activations are not silently extended.
The connection service must be running; a separate process keeps long note passes
away from device heartbeats. Folder identity and account binding are checked again. Changing the pairing or the note folder needs a
renewed activation. Deactivating or revoking rights deletes no copies.

Verification: `tests/test_note_sync.py`, native `test_wissen_sync` and the existing
`test_wissen`. The earlier live script against the Python server has been removed since R26;
the note contracts check the native server routes.


## Shared areas, folders and attachments

In the server sync, a shared
team area can be chosen besides the private area. Changing the area needs an empty local folder;
members and write rights are checked on every API call. Revocation of rights
deletes no local copy. The server still stores note texts in plain text
within the access-protected area; this is not a vault function.

Note paths are transferred with their revisions. New collections are created
safely. Moves use a permanent local intermediate state:
create and check the target file, then remove the unchanged source. An
abort continues this flow; differing files are kept.

“Synchronize linked images and attachments too” is switched off separately.
Once activated, relative Markdown references to regular files in the
notebook folder `attachments` are transferred as immutable content. External
URLs, other local folders and symlinks are not copied along. At most 16
attachments/64 MB per note, 16 MB per file. Confirmed content checksums prevent
repeated uploads. Content that has arrived is checked and does not overwrite
changed local files. Original local attachments are kept.

## Extension for empty collections (7 October 2026, source state)

New clients negotiate `note_collections_v1` through `/bridge/me`. Empty collections
use the same collection table and the existing `notes` approval. The
sync compares the fully read set of names before writing;
differing server states are read again. Local adoption is journaled
beforehand. Non-empty local folders are kept when a collection has been removed
and reported as a conflict. Old servers and clients keep the note sync.

The web view updates notes and collections in the background without replacing an active
draft. Collections can be renamed and moved there, keeping
the note IDs and contents, with a new revision per changed note.

Verification: `tests/test_note_native_sync.py` connects two real native notebook
adapters with ASGI and an isolated PostgreSQL database. `LUMEN_DESKTOP_SOURCE`
can specify the desktop source directory; `LUMEN_NATIVE_SITE` optionally the matching
native Python packages (Gio). Without native dependencies, this integration is
visibly skipped. Server contracts are in `tests/test_note_sync.py`, local
resumption and conflicts in `test_wissen_sync_folders.py` in the desktop repository.
