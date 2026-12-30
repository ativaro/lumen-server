# Editing as a new variant

Photo details → Editing and variants → Edit photo. Clockwise
rotation, percentage crop after the rotation, brightness, contrast and
saturation. “Create new variant” starts a controllable task.
Its result is a new PNG file in the source folder, an original of its own with
previews. The original bytes and version stay unchanged. Recipe, renderer
and source are recorded in photo_variants; source and resource rights are
checked at start and at the atomic publication. Deleting the source does not
block because of a historical source reference. Editing steps are
visible in the interface. The comparison uses the real original and result bytes
with a shared zoom and relative scroll position, not a CSS simulation.

The source is a specific file version, not a moving reference to a
version that replaces it later. Export is exactly the stored variant. Variants
can be renamed and moved to the trash normally through Lumen Photos/Drive.
Resetting the recipe only resets the inputs that have not been started yet.

Deliberate limit of this step: JPEG/PNG up to 64 MiB/40 MP, at most 8 bit.
Embedded ICC, gamma and chromaticity profiles are rejected with an understandable
error as long as managed color conversion is not qualified. Camera,
location and person metadata are not copied into the edited PNG. This
is not a completed format or color management acceptance of F2/B7.

Checks 2026-10-09: 23 backend tests (variants, existing previews, import,
task control), real Go decoder and editing tests with alpha, rotation, crop,
color recipe and a disallowed profile. The browser created a real
black-and-white variant from the synthetic mountain lake photo; original and variant visible
in the synchronized comparison. Acceptance screenshot, not in the repository.
Independent review of the time: internal storage assignment in the variant link corrected. No push.

Addendum: additional test for abort and source version change before publish passed.
Installed in photos-variants:fafe0df, Migration093, API healthy.

## Local models (2026-10-09)

Photo details → Edit with local models offers Remove background (BiRefNet_lite, since 2026-12-09; see the addendum),
2×/4× Upscale and Reduce noise and blur (Real-ESRGAN general-x4v3,
with adjustable denoising). The output stays a new PNG variant;
model names and SHA256 are recorded in addition to the recipe. No upload,
no downloading at run time. Source projects, revisions, licenses and pinned
weights are in THIRD_PARTY_NOTICES.md and deploy/fetch_photo_edit_models.py.
The architecture file of Real-ESRGAN is taken from the project, not rebuilt
anew; the image build converts it with the weights to ONNX. BiRefNet_lite
comes as an ONNX file of the authors, which the image build rewrites (same weights,
deformable convolutions as one operator). Both are executed
by `lumen-photo-ai` on ONNX Runtime, without Python.

Limits: JPEG/PNG up to 8 MP input, at most 40 MP output, 15 minutes per
model run. CPU with two threads, separate process, file system boundaries and without
network. Stop or revocation ends the process; only the current task may
publish. Color profiles are converted to sRGB with LittleCMS for these
model operations; unqualified 16-bit and gamma inputs stay rejected.
PNG transparency including palette tRNS is preserved. EXIF/GPS and
camera information are explicitly removed before the PNG export.

Qualification: three operations with real pinned weights; 13 photo/edit
backend tests and 12 import/task control regressions passed. Additional
alpha/GPS regression through all three models: five edit tests passed.
Offline container with 2 GiB of RAM and 2 CPUs: 3200×2400 → 6400×4800 in 101.5 s,
measured peak demand of the child process about 507 MiB. Removing the background of the synthetic
1254×1254 person image with the smaller model of the time (since replaced, values in the addendum of 2026-12-09): about 1.4 s, 752 MiB. These are single measurements on the
development machine, no time guarantees. The browser started a real task
and showed the stored transparent variant in the comparison.

Still open for the model rollout (for mask correction see the following addendum):
crop preview before upscaling, separate optional face reconstruction
and broader quality and color qualification. Automatic background removal can
assign fine contours or objects wrongly. Model enhancement can change details;
the comparison with the preserved original is part of the way of using it.

Installed: API/worker `lumen-server-photos-ai:f3cc83c`, web
`lumen-server-web-photos-ai:f3cc83c`. A real HTTPS browser started background removal
of 03-freunde.png; the installed worker successfully published a
separate variant. API healthy. Backup including DB under
`.runtime/photos-ai-backup-20261009-094420/`. No push.

## Mask correction

For cutouts and corrected masks, “Refine mask” opens its own
brush view. Remove/Restore visibility, radius, undoing the last mark
and discarding changes can also be operated by keyboard.
Saving creates a new variant with the marks in the recipe. Alpha in the PNG
is the permanent mask; hidden RGB is kept for later corrections.
No new model run and no access to parents removed in the meantime is needed.

The preview specifically decodes the 8-bit RGB(A) PNGs created by Lumen without
canvas premultiplication loss. All five PNG filters and size limits
are checked. Brush circles use the same pixel coordinates as the Go export.
Limited to 8 MP, 1000 marks and 200 million possible pixel visits per
save. JPEG previews show transparency on a checkerboard; the PNG export
stays transparent. JPEG previews that already exist stay unchanged until processed
again. The variant list contains up to 100 current results
over at most 16 derivation steps; deeper chains stay individually editable.

Checks: 27 backend tests with real model weights, Go pixel/PNG round-trip tests,
Node decoder check, web build and independent read-only review passed.
Browser: remove/restore/undo, saving the task, the new variant
appears at the reference photo and can be edited again. Acceptance screenshot, not in the repository.

## Background removal with BiRefNet_lite (2026-12-09, amended 2026-12-10)

Background removal runs with BiRefNet_lite (MIT) instead of the earlier, smaller model, whose weights had no
license statement. The authors’ ONNX file is pinned by checksum
(`deploy/fetch_photo_edit_models.py`, `rust/photo-ai/src/edit.rs`) and rewritten during the image build
(`deploy/convert_photo_edit.py`): the same weights, but each of the 20 deformable convolutions, which the file writes out in
120 nodes each, is one node of the ONNX operator `DeformConv`. The image is squeezed to 1024 × 1024, the
mask is the sigmoid output of the model and, as before, is stretched to the image size with Lanczos and multiplied by
the image’s transparency. The mask is no longer spread over the whole value range: an image without
a recognizable foreground (for example a small person at night) yields an empty mask, which can be completed by hand with “Refine
mask”.

Measured on the development machine (two threads, one run after the other, within the address space limit of the
model process of 6 GiB, 21 images and 5 edge cases): 3 to 5 s run time, 5.4 to 7.5 s processor time, peak demand of
address space 1.9 to 2.1 GiB, of which 1.8 to 2.0 GiB actually used. The demand hardly depends on the image, because the model
always sees 1024 × 1024. The written-out version of the authors needed 6.5 to 6.75 GiB of address space and did not fit
into the 6 GiB; the masks of the two versions differ by at most one brightness level.

Removing background, upscaling and restoring run one at a time across the whole server, even with several people: they
are under a shared lock of the queue (`photo-editing`, `rust/src/worker/clock.rs`), the next
task waits visibly in line and occupies no slot of the worker in the meantime. The reason is memory: a background removal
takes about 2 GiB of the [worker’s memory](../storage.md#docker-resources). Mask correction, rotation, crop and color load no model
and do not wait for it (upscaling 3200 × 2400 took a good 100 s on two cores).
