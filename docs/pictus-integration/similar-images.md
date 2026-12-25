# Comparing visually similar photos

As of 2026-10-09. In the photo details, “Compare similar photos” leads to a
large comparison view. The reference photo and at most 30 suggestions are shown side by side with
file version, size and original download. No action is
preselected. Assigning to albums and confirmed moving to the
recoverable trash use the existing Lumen multiple selection.

New previews locally compute a 128-bit fingerprint of the horizontal and
vertical brightness differences on 9×9 pixels. Transparency is composited
onto white; a brightness range below 24/255 is skipped as having too little structure.
Candidates have at most ten differing bits and a similar aspect ratio
(±10 percent). Byte-identical files stay in the separate duplicates area.

This is a simple structure comparison, not semantic search or a statement about
identity. Color variants and slight brightness changes can match;
strong crops, other perspectives and details can be missed.
Dissimilar content can have similar structures. The interface therefore calls
the hits suggestions. Originals are not changed. No model,
no network connection and no new dependency for the comparison data.

## Preparing existing stock

Under Duplicates → Local comparison data, prepared and missing photos are
counted. An explicit action creates at most ten existing photo tasks.
Individual tasks show file names and can still be stopped and repeated. The normal
task limits apply. The note and AI approvals are not changed.

Each request is atomic and idempotent; a retry after a lost response returns
the same tasks. Files already attempted do not block later batches.
Errors are repeated specifically through the task concerned. A single photo
can be prepared directly in its photo details. Photos with little structure count
as prepared but deliver no comparison hits.

Resource rights/RLS and current originals that are not in the trash are checked before
query and processing. The existing publication block on
abort, version change or revocation of rights is kept. Comparison data is
bound to the fixed file version and is stored in its preview metadata.

## Evidence

- 18 targeted backend regressions for photos/OCR/organization/similarity; after that
  both similarity tests passed again after the error progress fix.
- Real preparation with twelve PNG files: batch limit, another account, lost
  response after completion, trash and outdated version.
- Ten broken new files ahead of a valid old file: the next batch reaches
  the valid photo, no endlessly repeated series of errors.
- Go: brightness variation, scaled-down JPEG, different structure,
  low-structure transparent image and the previous EXIF, mask and preview regressions.
- Web build; browser: brightened test variant found, comparison opened,
  Escape/return focus/reopen, manual selection/confirmation/trash/restore.
  After a successful action, focus stays on the comparison heading.
  At 360 pixels, no horizontal overflow of the comparison dialog.
- Independent static review after fixes: APPROVE.

No broad qualification of the recognition on private photo collections yet; the
prepared test data is synthetic. Very large collections need further
preparation steps and possibly a later index optimization.

## Historical installed state of 2026-10-09

Installed on 2026-10-09 from b4c0841: API/worker
`lumen-server-photos-similar:b4c0841`, web
`lumen-server-web-photos-similar:b4c0841`. All 103 Python files in the image
compared with the clean worktree. API/DB healthy; web reader, OCR and local
editing models preserved. No migration or permission change.

In the HTTPS browser, the existing seven demo photos were explicitly prepared;
all seven tasks completed in the installed worker. The comparison of the
mountain lake finds its black-and-white variant and shows both originals side by side
without preselection. No photo deleted. Acceptance screenshot, not in the repository.

Manifest/DB backup before installation:
`lumen-server/.runtime/photos-similar-backup-20261009-143925/`.
Previous images: `lumen-server-photos-series:43affe8` and
`lumen-server-web-photos-series:43affe8`. No push.
