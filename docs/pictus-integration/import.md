# Photo import from approved sources

Current source contract: a deliberate import from an already approved
server source. The test figures below refer to the first
import state of 2026-10-09; they claim no installation state of today.

Under **Lumen Photos → Import** you choose an approved Lumen source. A relative subfolder, recursive search, an existing Drive target folder and an existing album are possible. The preview persists all found files with size, format and reason for exclusion. Supported images and videos follow the same [format definition](formats.md) as
upload and the Photos catalog. Large originals use the [limited copy and
preview path](../large-sources.md). Unsupported formats and symlinks are
listed with the reason for exclusion. At most 10,000 entries, 32 folder levels or 20 seconds per preview; larger scans are rejected completely, not silently cut off.

An ordinary Lumen task copies the files. Each successful file or album completion is stored together with SHA-256 and a file reference. Stopping keeps files already taken over. Resuming only processes open or failed entries. File name, size, inode and modification time are checked; changed files require a new preview. Source, current resource rights and target are checked again. The task state and its generation bound the publication. Identical image bytes are only reused within the same authorized storage assignment and only among suitable current photo originals. Name conflicts overwrite nothing.

Lumen source access with `O_NOFOLLOW`, the storage and quota mechanism, RLS, albums and task control are reused. Pictus `folderimport/service.go` provides the flow and the scan/run separation as a reference; its host path and DB implementation is not taken over unchanged. The original source is not changed.

## Verification

- `tests/test_photo_import.py`: 5 successful cases for preview, real byte takeover and checksums, album assignment, repeated scan, quota/duplicates, wrong MIME type, symlinks/traversal, another account, source revocation, changed file, abort/resume, stale worker and album deletion.
- Existing photo, library, source, project photo and task control regressions together with the first three import cases: 23 passed.
- TypeScript/web build and Ruff passed; existing Vite bundle and kdbxweb warnings remain.
- Browser `127.0.0.1:18790`, own synthetic test account: 6 image files and 3 excluded files in the preview; 4 existing images recognized, 2 new files taken over; the report shows completion and checksums. Evidence: acceptance screenshot, not in the repository.
- Independent static review: album FK, pessimistic quota check and unsuitable MIME deduplicates corrected and proven with regressions. Report pagination uses fixed pages, so that polling does not remove rows loaded later.

## Historical remaining scope of 2026-10-09

The plan of the time listed large/resumable browser uploads, video and special formats,
complete Pictus metadata migration, folder hierarchy as album structure and a
large NAS and recovery acceptance separately. Video and special formats and large originals
have since been described in the format and source contract linked above. From this
follows no acceptance of a complete Pictus migration or of any NAS. Currently, files are copied into a chosen existing Drive folder; source subpaths stay in the report. No private source release was set up and no private collection was imported.

## Automatic previews and resumption

After the bytes are taken over, the same stoppable import task creates the missing previews with the existing limited image processor. Originals and previews are published per file, bound to the generation. Originals already taken over are kept on abort. Resuming previews only no longer needs the former NAS source. Report and resume take missing previews into account. Storage objects that were not published have task- and generation-specific keys and are marked for safe cleanup after error, abort or recovery.

Additional test: abort during the preview, originals kept, source then disconnected, resuming repairs both previews. Import and photo suite previously 15 passed; for the final import run after the review fix see the runtime evidence. The shared regression of photos, sources, tasks and knowledge approvals is logged in `.runtime/photos-expansion-tests.log`.
