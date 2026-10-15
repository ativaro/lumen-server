# Lumen Drive — Klarraum

Files uses the dark Klarraum layout: navigation and folders on the left, searchable file list or grid in the centre, and a persistent preview/details inspector on the right. All displayed data comes from the current workspace; no demonstration files or simulated buttons are shipped.

## Available

- Single-file uploads/drop (64 MB), downloads, name search, sorting, list/grid views and multi-selection.
- Workspace folders (one level), file rename/move with conflict checks, per-user favorites, recoverable trash. The All files view includes files in folders. Trash does not revoke existing member access to immutable file versions or references and does not free storage.
- Explicit replacement uploads and older-version restoration preserve previous bytes. Metadata revisions reject stale edits; duplicate active names are checked within the destination folder. Restoring trash never overwrites another file.
- Actual image/text preview; double-click or **Open in Lumen Reader** opens the selected file. Reader supports PDF with pages/zoom/version-bound marks, raster images, UTF-8 text/Markdown (up to 2 MB), and browser-supported audio/video. It returns to the same file in Drive. HTML/SVG remain escaped text; Markdown does not load embedded images. Office/binary formats have an explicit download fallback. Versions and recorded file activity appear in the inspector. Text/Markdown/JSON/CSV up to 60 KB can be attached to a new Lumen draft; the user sends it explicitly.
- Sharing shows existing workspace members/roles and copies an authenticated link to that exact downloadable version. It does not grant access, invite anyone or change workspace permissions. Public links, per-file invitations and desktop offline sync are not implemented here.
- Server directory browsing remains available in its own navigation section. Storage reports include every version and trashed file. At most 1,000 active and 1,000 trashed current files are listed, with an explicit limit notice.

Folders are currently created and used as destinations; nested folders and folder deletion/renaming are not part of this slice. This is a file manager, not a collaborative Office editor.

## Checks

`pytest -q tests/test_files_organization.py tests/test_file_versions.py tests/test_access_matrix.py tests/test_reader.py tests/test_task_context.py tests/test_artifacts_events.py tests/test_sources.py`

The organization regression covers reader/stranger isolation, personal favorites, stale edits, foreign-folder rejection, rename/move across versions, trash recovery/name conflicts and storage accounting.

Reader routing check: `node --experimental-strip-types --test scripts/test_file_view.ts`. Authenticated metadata/media-preview boundaries are covered by `tests/test_reader.py`.


Files enthält nur Nutzerdateien. Gesprächskontext, Notizanhänge und automatische Auftragsergebnisse gehören zu den jeweiligen Apps. Bei Auftragsergebnissen und im Reader legt **In Drive speichern** eine unabhängige Kopie an. Bestehende berechtigte App-Verweise funktionieren weiter. Gedächtnis wird in **Lumen Wissen → Gedächtnis** verwaltet und dort exportiert. Details zu Herkunft, Altbeständen und Speicherzielen: [Speicherklassen](storage.md#sichtbarkeit-und-belegung).


## Naming compatibility

The server app is now Lumen Drive. Existing `/api/files` routes, file identifiers
and links are unchanged. The native desktop file manager remains Lumen Files.
