# Collections and places · 2026-10-08

Currently, Photos offers albums, personal favorites, trash, places and the
photo sequences described below. Place names and multiple selection now
exist; see [places](places.md) and [organizing](organizing.md).
The following first delivery description and its open
items refer to **2026-10-08–09**, not to today’s full scope.

## Historical first collections delivery

User feedback: delivery A is insufficient as a Pictus replacement. Complete library operation remains the goal; the first grid view is not a UI acceptance of the full scope.

Implemented in the working branch:
- Internal navigation for all photos, collections, personal Drive favorites, places and trash.
- Create, rename and delete albums; add and remove photos. Assignments follow the file family. Deleting an album changes no originals. Read rights and revision protection also apply to changes of the assignments.
- Trash and restore use the existing Drive actions.
- Places from processed GPS metadata, groups in 0.1-degree cells, paginated list and local Natural Earth map with photo selection. No external geocoding or map service. Place names, travel history and year filters are still open.
- With larger collections, photos, albums and places are loaded page by page. Virtualization and multiple selection remain open.

Verification: 11 photo and library tests; a real browser path for create, add, rename, delete, favorite, trash/restore and DE/EN at 320/390/768/1440 pixels. An existing worker death test had a race when reading /proc; fixed, green afterwards. Independent source review PL-1 to PL-3 fixed and rechecked.

Further decision of the user: a locked folder with passkey + recovery key, without PIN access. The [locked folder](locked-folder.md) has since been added. The decision on local person recognition is still pending. People, clean-up, import, complete migration and the remaining Pictus functions are still open.

## Photo sequences (2026-10-09)

Under Duplicates, “Identical files” and “Photo sequences” can be compared
separately. Sequences take over the EXIF group rule from Pictus
`server/internal/quality/tidy.go` (`queryBurstCandidates`/`burstKey`, 9c532102):
same second, source folder, camera and dimensions. Lumen additionally includes the
storage and data owner. Invalid time values, old versions, trash
and protected media do not get into the group. Grouping happens before the
page limit; large sequences stay completely reachable through cursors.

These are hints of sequences, not visual similarity recognition. Pictus’
file name heuristic, sharpness rating and automatic keep recommendation are
not taken over. Previews side by side, file versions, original download and
the existing manual multiple selection use the same Lumen actions. No
preselected deletion; the trash can be restored.

Four organization tests including differing folder/camera/dimensions,
date, another workspace and a later version change passed. Web build
and a real browser comparison of two explicitly synthetic sequence fixtures
passed (`lumen-serien-test.jpg`). Independent review after protection against
tab switching during pagination: APPROVE. No new migration or models.

Installed as 43affe8 (`lumen-server-photos-series` / `lumen-server-web-photos-series`),
API healthy, OCR and image models still ready. HTTPS sequences area checked;
the existing private demo collection contains no matching camera sequences,
the empty state says so. No push.
