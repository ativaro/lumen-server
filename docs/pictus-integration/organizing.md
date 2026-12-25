# Multiple selection, duplicates and memories

Functions present in the source state. The tests and browser pictures named below
belong to the isolated acceptance state of 2026-10-09, not to a new installation.

- Add several photos (up to 100 per action) to an album or remove them from it, or move them to the trash or restore them together. Actions are atomic and check file revisions, resource rights and target folder. The trash needs confirmation of the selection. When the place or view changes, the multiple selection is discarded.
- Exact duplicates by SHA-256 within the authorized library, comparison with previews and original downloads. Selection is manual, no automatic deletion. Visual similarity and sequences are separate views, see the
[similarity comparison](similar-images.md) and [photo sequences](collections.md#photo-sequences-2026-10-09).
- Year view, “On this day” and “No capture date”. Only valid numeric capture dates from photo metadata; no import date as an invented capture day. Today is determined in the browser’s time zone. EXIF wall-clock time is not output afterwards as UTC. Invalid or missing dates appear as undated.

Checks: 3 organize tests and 1 timeline test with real PostgreSQL queries. Another account, stale revisions, atomic name conflict on restore, deleted target folder, album actions, UTC/Los Angeles/Zurich year boundary, invalid calendar dates and PostgreSQL special values checked. TypeScript/web build successful. A static review found and confirmed corrections to lock order, restore target, place change and load-more navigation; the date format is additionally restricted before PostgreSQL parsing.

Real browser path in the test account: two synthetic files moved to the trash together and restored; an exact mountain lake duplicate compared; a memory/2023 opened from an explicitly set synthetic capture date. No private images changed. Evidence: acceptance screenshot, not in the repository.
