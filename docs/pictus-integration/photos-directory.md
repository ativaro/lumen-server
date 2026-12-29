# Photos library and Drive directory

In the Photos settings you choose an existing, writable
Drive folder and activate the library. This folder and its subfolders
determine the content; the physical storage for originals and previews is
assigned independently under **Settings → Administration → Storage locations**.

Libraries are resources of their own with `library_id`, current management right
and revision. There is no global workspace or project selection. A
new personal library belongs to the account; existing shared libraries
keep their rights. Changing folders or deactivating moves or deletes no
files, albums or edits. A vanished folder does not extend the
library to all of Drive. The personal locked folder stays separate.

## Current interface

- `GET /api/photos/settings` returns `libraries`, `can_create`, `enabled` and
  `available`; with `?library_id=<uuid>` a specifically authorized library.
- `PUT /api/photos/settings` receives `library_id` (`null` for a new one),
  `enabled`, `folder_id` and the `revision` last read. Unknown
  parameters select no target.
- Activating needs a valid folder. A missing management right,
  a revision changed in the meantime and another’s or an invalid folder are
  rejected. New uploads and imports check the target again before writing.
- Album and original rights stay independent. Belonging to the library alone
  extends no rights to linked originals.
- Formats and current limits: [format path](formats.md), large originals:
  [source and preview processing](../large-sources.md).

Sources: `rust/src/photo_library.rs`, `web/src/photo-settings.tsx`, Migration106.

## Automatic previews

The worker automatically prepares existing and newly added images of activated
libraries, even without an open browser or a connected
client. A queue of its own processes at most one image at a time;
at most two tasks are queued, one per account. Conversations keep their
own queue and task limits. The gallery only reads the progress
and shows finished previews automatically.

Originals, library boundaries, access rights and storage quotas are kept.
Locked photos, videos and deactivated libraries are not prepared automatically.
When automatic analysis is enabled, the worker also looks for missing analyses.
After a failed automatic preview or analysis it waits one minute, then two minutes.
From the third failure on, the wait starts at one day and doubles after each
further failure. Discovery still counts these analyses as failed. A manual attempt
resets the count. The worker respects pauses and cancellations and leaves missing
previews to the import while it runs. OCR and editing require a manual request.

The existing image responses stay `200`/`304`; `ready` and `processed_at`
mark available previews. The browser keeps using its
existing cache contract. Automatic preparation needs the same
image processing and the same assigned storage as manual previews.
For maintenance work, `LUMEN_PHOTO_PREVIEWS=false` stops new automatic tasks after a
worker restart; existing tasks continue.
Without this setting, preparation is activated.

Sources: `rust/src/photo_producer.rs`, `rust/src/photo_publish.rs`, Migration153.

## Historical library acceptance of 2026-10-09

The following acceptance applies to the library contract of that time (before the
conversion to independent library IDs), not to the old workspace selection.

Automated regressions: roles, missing or foreign folders, revision conflict,
subfolders, moving out of the library, switching/deactivating,
reader access outside, import duplicates, upload and worker check before commit,
10 001 photos with pagination as well as the existing photo processing.

Verified: 28 targeted photo tests passed (including 10 001 images),
16 additional Drive, upload and import checks passed, one existing
environment-dependent check skipped. Further analysis, OCR, variant and
project regressions in the combined run passed; three existing
model tests skipped. Browser: activation, persisted selection,
subfolder image in Photos and double-click outside opening Reader checked.

Installed locally: API/worker `lumen-server-photos-directory:f0ccbe6`, web
`lumen-server-web-photos-directory:f0ccbe6`. Migration 094 and the installed
source hash checked; API/DB healthy, worker/web running. Manifest and database
backed up beforehand under
`lumen-server/.runtime/photos-directory-backup-20261009-192327/`.
The HTTPS settings show the activatable library and existing
Drive folders. The real choice of folder is left to the user; no real
files were re-sorted. Browser evidence: acceptance screenshot, not in the repository. No push.
