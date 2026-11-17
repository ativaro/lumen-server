# Photos format decoders

The working raster of a photo is made by `lumen-backend photo-raster` (see
`rust/src/photo_raster.rs`). JPEG, PNG, GIF, BMP, TIFF and WebP are decoded by
the `image` crate with its decoders zune-jpeg, png, gif, tiff and image-webp,
JPEG XL by jxl-oxide; embedded ICC profiles are converted with moxcms. Exact
versions, license expressions and original notice texts of these crates are in
`licenses/rust/manifest.json`.

Photos additionally invokes ImageMagick `convert` (HEIC/HEIF input, WebP
delivery), libavif's `avifdec` (AVIF input; Debian package `libavif-bin`
0.11.1, BSD-2-Clause) and FFmpeg/FFprobe (video) as separate, offline native
programs. Their Debian packages and dependencies retain their original
copyright/license files under `/usr/share/doc/` in the image. Exact package
versions are pinned in `deploy/Dockerfile.rust`. `libjxl-tools` stays for the
document reader.

Camera RAW is developed by the separate programs `dcraw_emu` and `raw-identify`
of LibRaw 0.22.1 (LGPL 2.1 or CDDL 1.0; LGPL 2.1 is used here). The image build
compiles them from the unchanged source archive in `libraw/`, whose SHA256,
origin and build command are in `libraw/provenance.json`; `libraw/COPYRIGHT`
and `libraw/LICENSE.LGPL` are LibRaw's own notice and license text. No GPL
demosaic pack is part of that archive. The programs stay replaceable: build
the two targets from a modified archive and put them at `/usr/bin/dcraw_emu`
and `/usr/bin/raw-identify`.

No Pillow, pillow-heif or pillow-jxl-plugin wheel decodes photos; Pillow remains
only inside the separate photo AI environment (`/opt/photo-ai`).
Only normalized SDR stand-image previews are claimed. Originals, animation,
additional pages and original high-bit-depth/HDR data remain in the source file.

Camera qualification uses only CC0 samples from raw.pixls.us. URLs, camera names,
licenses and SHA256 values are in `tests/photo_raw_manifest.json`. These images
are test inputs and are not included in the application image.
