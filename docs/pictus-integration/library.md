# Approved draft: Library

The following report describes the approved first library design
of **2026-10-08**. Its person and project functions that were missing then and its
format limits are not a catalog of today’s functions. Current library identities
and formats: [Photos directory](photos-directory.md), [formats](formats.md).
Pictus paths in the origin table are external original sources, not missing
Lumen files.


2026-10-08: the user approved **Library** with optional photo details from the three
drafts. The starting point of this delivery is server `42beb20`.

## Actual reuse

| Lumen | Origin Pictus `9c532102` | Adaptation |
|---|---|---|
| `web/src/photo-grid.tsx` | `web/src/components/VirtualGrid.tsx`, complete source code | Scroll container offset, single-column loading of more, bounding when the list is shortened, focus return and keyboard navigation |
| `web/src/photo-lightbox.tsx` | Operating core from `web/src/components/Lightbox.tsx` | Identity-bound preview, limited preloading of neighbors, temporary rotation and axis-bound pointer swiping; Lumen data/URLs, native dialogs and existing actions instead of the Pictus store, roles and API |

This is **not a complete takeover** of the Pictus lightbox of 879 lines.
Face boxes, ratings, sharing and the Pictus vault connection are not
ported here. The existing Lumen album, favorite, trash, place and
passkey functions are reused. Their backend contracts do not change.

## Behavior

- An image-oriented grid instead of file cards; small previews, favorite mark,
  file name on selection/hover/focus. Missing previews stay recognizable.
- A click opens the large photo view. Arrow keys and swiping change photos;
  Escape closes, focus returns to the matching tile. No automatic
  download of the original on a preview error.
- “Photo details” in the grid activates the side selection view. “Open full view”
  switches from there to the lightbox. In the lightbox, metadata can be switched on separately.
- Album, favorite, trash, original and Drive actions are with the
  selected photo. Preview tasks stay reachable in the photo details.
- Albums are additionally reachable directly through the photo library. The grid loads
  further pages and renders only the current window; the manual
  load-more button stays for error cases and assistive use.
- People/subjects and “Attach to project” are not taken over from the draft as buttons
  without a function. People need the model decision that is still open;
  project material currently supports text context, no image references yet.

## Evidence

- `npm --prefix web run build`: TypeScript and production build green.
- 17 PostgreSQL/API tests: `test_photos.py`, `test_photo_library.py`,
  `test_photo_locked.py`, `test_files_organization.py`, `test_file_versions.py`.
- `web/tests/photo-grid.html`, through Vite in a real Chromium: 10,000 **synthetic
  UI entries**, fewer than 100 rendered tiles; focus element 9876,
  Home/End/arrow keys, nested scrolling, single-column end and shortening
  to ten entries. This is not an import test with 10,000 files.
- `scripts/check_photos_browser.cjs`: real local API, Drive and task return path,
  search, focus, byte-identical original and DE/EN at four screen widths.
- `scripts/check_photo_collections_browser.cjs`: create albums, add,
  rename, delete; favorite, trash and restore against the real API.
- `scripts/check_photo_viewer_browser.cjs`: preview, arrows, swiping, rotation,
  nested dialog, focus, DE/EN 320–1440 px; simulated HTTP errors for
  preview retry and visible mutation errors. No external images or models.
- The browser test found an interrupted swipe gesture during a metadata refresh.
  The pointer listener now stays for the same photo ID and uses
  the current navigation callback. Fast paging immediately before the
  swipe is covered in the repeatable test.

Full Pictus parity stays open in the existing `todo.md`.

## Installed on 2026-10-08

Source state `9907ac2` is integrated into the main checkout. Only the
web container was replaced by `lumen-server-web-photos:9907ac2`. API and worker
keep their container IDs and the image `lumen-server-memory:d894dd5`; API healthy,
worker running. No data migration in this delivery.

HTTPS delivers the checked photo artifacts byte-identical to the local build:

- `photos-C776Chvn.js`: SHA-256 `709f71195f8e4cb30a6846eaed40a30edf65aa36fcb970111335a92b98e12ff9`
- `photos-D7RrkOJe.css`: SHA-256 `b91d84e5ee4eb81d12fb8f616154af8b974c35d07ceab13a2b6730aec8cf713e`

The browser checks ran against a separate local test database with
synthetic photos, additionally with the production CSP rules. No sign-in
to the private production account for this check. Rotated photos were checked
within the image area after the animation had finished.

Rollback path: set `services.web.image` in the local `compose.override.yaml` to
`lumen-server-web-memory:d894dd5` and recreate only `web` with
`docker compose -p lumen-server --env-file .env -f compose.yaml -f compose.override.yaml up -d --no-deps --no-build web`.
Saved configuration and container identities are under
`lumen-server/.runtime/photos-library-backup-20261008-162316/`.

## Additional check on 2026-10-09

The current grid with 10,000 synthetic UI entries was checked in the browser again:
a jump to 9876 renders 45 tiles, End reaches 9999 with 30 tiles. A new
PostgreSQL/API test goes through all 10,001 file entries across 101 cursor pages without
gaps or duplicates (2.74 s for the whole test). This qualifies catalog and virtualization,
not an import or image analysis of 10,000 real files.

Real test library: opening and closing a photo returns focus to the same tile.
Signing out and signing in with a second empty account shows zero photos,
no tiles or previews of the previous session. No persistent photo cache.
Returning from other Lumen apps currently starts the photo view anew; for
this further convenience, no state keeping has been built yet.


## Returning from other apps (2026-10-09)

Navigation remembers in memory the area, album/place/discover filter,
search, photo details mode, opened photo and grid position. When switching to
Drive, projects or tasks, the photo view is still torn down completely.
On return, the pages visited so far and the selected photo are loaded
fresh through the authorized APIs before the position is
restored. No persistently stored photo cache, no additional dependencies.

Account change and sign-out discard this return state.
A new direct photo link takes precedence. Forms, multiple selection and
unlocked folder keys are not restored. With fewer photos,
the scroll position is adjusted to the remaining length. After a browser
reload, a new view begins. Collections visited very deeply need
several page requests again on return; a later anchor API can
shorten this. The paginated album and place overviews are first loaded fresh.

Evidence: web/TypeScript build; real API browser path search → photo → Drive →
apps → photos with the identical photo and search text. Repeatable browser fixture
`web/tests/photo-navigation.html`: 180 synthetic entries over three pages,
return to the remembered position (4055 px), catalog shrinking to five photos,
403 without visible photos, keeping view/favorites, account change back to the
library and a new photo link instead of the old filter view. The fixture is a
navigation test with controlled responses, not a proof of backend rights.

Installed as `lumen-server-web-photos-navigation:567dae2`; API/worker stay
on `lumen-server-photos-similar:b4c0841`. The live HTTPS click path demo album → search
mountain lake → photo → Drive → apps → photos confirms album, search text and photo.
Manifest backup under `lumen-server/.runtime/photos-navigation-backup-20261009-160618/`.
Acceptance screenshot, not in the repository.
No migration, no DB change, no push.
