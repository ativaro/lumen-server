# Lumen Photos: complete format path

Task of 2026-10-23: add to JPEG/PNG the formats GIF, BMP, TIFF, WebP, HEIC/HEIF,
AVIF, JPEG XL, DNG/CR2/CR3/NEF/ARW/RAF/ORF/RW2 as well as
MP4/MOV/M4V/WebM/AVI/MKV and Live Photos.

Starting point: installed source `794d9b4cb96c55d34cc0716943acd6945b3eb6a2`,
API/worker `3e13bce9685998be42ec5a2dd9896c070291ecdffc2491b536fa8cb20c0e0ea0`.
Its own Git worktree; existing sources and personal devices are kept.

## Implementation and acceptance

1. One shared format definition for upload, folder import and Photos catalog.
   A real preview through the existing limited offline process; originals
   unchanged, verified by size and SHA256 comparison. Test JPEG/PNG regressions along with it.
2. Additional image decoders, pinned including licenses. Decode synthetic
   image files and real published RAW samples. Check orientation,
   transparency, color profiles and damaged or wrongly named files.
3. Video posters and authorized playback including byte ranges and an
   understandable codec fallback. Connect photo and MOV in the same authorized folder
   as a Live Photo, independent of import order; revocation and
   trash must not show another person’s or an old companion file.
4. The interface uses Panorama and existing Photos/Drive building blocks.
   Check the actual browser with a synthetic account, a narrow view and
   keyboard; compare with the reference before completion.
5. Staging with real files, then a scoped takeover of the checked state
   according to the existing approval, with backup/rollback path and installed hashes.

Animated or multi-page image files get a still preview of the first
or primary image. RAW previews do not replace lossless development.
Not every camera or video codec is guaranteed by the file extension alone.
No global area selection; ownership, rights and original file versions are
kept.

## Progress

- [x] Image formats throughout and checked
- [x] Video and Live Photos throughout and checked
- Browser/Panorama check with the built interface has been done; the actual
  staging acceptance and installation with backup and rollback path are recorded in the
  associated external status record.

## Checked limits

Additional image formats are normalized to sRGB/SDR for display. For
animations and multi-page files the first/primary image appears; the
unchanged original stays downloadable. Stored image editing
stays limited to JPEG/PNG. The end-to-end encrypted folder keeps its
previous purely local JPEG/PNG/WebP path and sends no plain text to
the server for it.

Video gets a poster and an H.264/AAC MP4 playback up to 1920×1080;
a limited offline process, 128 MiB of output and at most 840 seconds
of transcoding. Container extensions do not guarantee every codec inside.
Live Photos connect JPEG/HEIC/HEIF with a MOV of the same name in the same
authorized folder, independent of the import order.

Checked before delivery: 116 Photos and 14 Drive sharing tests after the
rebase, an additional grayscale/alpha regression, a complete folder import with
23 real files, eight real CC0 camera families, native video playback in the
browser and in an isolated Qt WebEngine. UI in four themes and at 320–1440 px;
staging acceptance and installation are to be proven in the external status record.
