# Photo versions, trash and current views

As of 2026-10-09. The existing Drive files remain immutable versions.
A new version takes over the family and with it the manually maintained image text,
rating, personal favorites and album assignments. Preview, people and
subjects, in contrast, refer to the exact file version: old results are
not shown as results of the new file. Explicit Drive version references
stay directed at their previous original bytes.

## Change to the web interface

The existing event stream updates the photo grid, album and place counters,
Discover and open photo details after file events and finished
tasks. Events are combined over 250 ms; reconnecting triggers
a new query. Grid pages loaded so far are read again with current
rights. Errors hide the previous grid. Replaced or removed open
versions are closed; invalid multiple selections are discarded.
A file restored from outside does not stay as an open trash
photo. New preview generations and manual reloading allow the tile to be
displayed again after an image load error.

No new connection and no additional polling timer: the existing
server event connection is reused. No model, no migration,
no new library. Comparison lists that are already open keep their deliberately
chosen snapshot; actions still check the file revision. Memories
and comparison overviews are loaded fresh when opened again.

## Evidence

- Eight targeted backend tests for lifecycle, organization, library and
  encrypted external storage passed.
- New test: old and new bytes, rejected old preview, no old
  face or subject hits, album/favorite/image text/rating kept, outdated
  revision rejected, trash/restore and removing from/deleting an album without
  deleting the original. Analysis results as a controlled fixture,
  real preview generation and a real worker.
- External storage: a missing volume identifier blocks preview and task;
  after restoring it, original and preview are readable and a new task
  succeeds. The earlier failed task remains traceable.
- Browser with real test API/SSE: renaming from outside appears automatically,
  replacing closes the old photo view, the trash count updates,
  restoring from outside closes the old trash view.
- Browser fixture with 180 synthetic entries: updating keeps three
  loaded pages, a 403 removes old grid tiles. Web/TypeScript build.

## Still open

Permanent deletion including derivatives and freeing of storage is not implemented.
Trash and removing an album are not a final file deletion. Very many
pages already loaded cause correspondingly more queries on update;
a later anchor or range query can limit this. Physical NAS failures
were simulated with the volume identifier, no real drive was disconnected.

## Installation and live check

Web `lumen-server-web-photos-lifecycle:d01083b`, including the memory web state.
API/worker unchanged `lumen-server-memory-review:3b457bb`; API/DB healthy.
After the merge, web build and lifecycle test passed again.
Live HTTPS with two browser tabs: the demo mountain lake temporarily renamed in Drive;
the new name appeared in the already open Photos grid without a reload. The original name
was then set back in Drive and was also visible automatically in Photos.
No image bytes changed. Acceptance screenshot, not in the repository.
Manifest backup `.runtime/photos-lifecycle-backup-20261009-164906/`.
Only web restarted, no migration or DB structure change, no push.
