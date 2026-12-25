# Photos as project material

As of 2026-10-08. D1 uses existing project entries and their material list;
no new table, queue or context engine.

- On the photo: **Attach to project** → choose project, undertaking or task →
  **Attach photo as material**. Then jump directly to the material.
- In the project: **Material → Add photos**, search for the file name, choose the preview,
  attach and save. Clicking the photo opens the original in Lumen Photos.
- File ID and file version are linked. No copy, no moving and
  no additional shares. Project and original rights stay separate.
  A new reference must use the current permitted originals.
- Photos stay visual material. Neither image bytes nor photo titles or IDs are
  written into the model context through these attachments. The text context path
  stays limited to the previous types. Image understanding is still D2.
- Foreign, deleted, replaced and trashed files do not count as
  available material. No automatic update to a new version.
  Old references stay removable.
- Read access allows preview and opening, but no material change. Locked
  private photos are not Drive photos and do not appear in the selection dialog.
- The historical native project sync kept `server_attachments` including
  `kind=photo`. Current desktop projects open the server app; this old
  transport description is not a second native project editor.

## Evidence

`tests/test_project_photos.py` checks account and project boundaries, write rights and
revocation of rights, fixed version, exclusion from model context, exchange of the source
and removal of outdated references. Existing project, automation, sync,
context, photo, collection and locked folder tests are checked along.

`scripts/check_photo_material_browser.cjs` checks, on a separate real
local API with synthetic images, the way there and back, search, saving and
reloading, double assignment, removal without loss of the original, DE/EN at
320/390/768/1440 px and keyboard focus after closing the dialog.

The first state was checked with JPEG/PNG and at most 20 material entries.
Today’s library additionally supports the [extended format path](formats.md);
a material reference alone still produces no automatic image analysis.
No sharing across areas, no historical photo viewer, no
automatic analysis. A missing preview does not prevent opening an original that is still
available. The production library is not changed for tests.

## Historical installed state of 2026-10-08

2026-10-08, after integrating memory/connection options `065203b`:

- Implementation `26f43df`, shared source state `b66e73f`, additional
  native sync/replay test `9ed9c08`.
- 37 shared backend tests green (projects, automation, native sync, context,
  photos, collections, locked folder, pairing, memory sync). An additional real
  bridge round trip green. TypeScript/Vite and Ruff green.
- Browser path also green with the production CSP; existing lightbox checks
  including swiping, rotating, error display and nested dialog green.
- API/worker: `lumen-server-photo-material:b66e73f`, directly on
  `lumen-server-memory-choices:065203b` with only `projects.py` replaced.
- Web: `lumen-server-web-photo-material:b66e73f`. API healthy, worker and web
  running; no database migration. Before the restart no running or queued tasks.
- HTTPS hashes match the local build:
  `index-BXZ2sKTg.js` = `8ed545725e8268dbd68f10bd704c1dd646c92e446683316598febe07324d2142`,
  `photos-CvSR7_sx.js` = `c508900d0e1fc9c4e060607a8314d3385c81d15199881e001ec1c31b65bd937f`.
- API/worker hash of `projects.py`:
  `d9784e20f2a83878aeefa6f92d172a00f9cc4d139f211699b2952ec35501c4a0`.

Backup of the previous Compose override and the image and container identifiers:
`lumen-server/.runtime/photo-material-backup-20261008-170014/`.
The previous images were `lumen-server-memory-choices:065203b` (API/worker) and
`lumen-server-web-memory-choices:065203b` (web). For a rollback, change only the affected
image fields and keep later configuration. As soon as photo references have been
stored in projects, keep the compatible backend version:
the old project code cannot process `kind=photo` yet. Do not delete any references
automatically for the sake of a rollback.

The production check covers installed code, delivered web files
and service state. The use check uses a separate local database,
no private production photos. No push.
