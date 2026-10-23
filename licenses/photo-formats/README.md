# Photos format decoders

Photos invokes ImageMagick `convert`, JPEG XL `djxl`, and FFmpeg/FFprobe as
separate, offline native programs. Their Debian packages and dependencies retain
their original copyright/license files under `/usr/share/doc/` in the image.
Exact package versions are pinned in `deploy/Dockerfile`.

RAW decoding uses rawpy 0.27.1 (MIT) and its bundled LibRaw 0.22.1 (LGPL 2.1).
Unchanged license texts, matching source archives and SHA256 provenance are in
`rawpy/`. The qualified wheel reports `DEMOSAIC_PACK_GPL2=False` and
`DEMOSAIC_PACK_GPL3=False`. This dynamically loaded codec remains replaceable in
the separate `/opt/photo-ai` environment. The rawpy source archive includes its
build instructions; LibRaw source is supplied alongside it.

No pillow-heif or pillow-jxl-plugin wheel is added to the distributed runtime.
Normal Pillow handles JPEG, PNG, GIF, BMP, TIFF, WebP and AVIF. HEIC/HEIF and JPEG
XL are converted by the standalone tools; rawpy supplies sRGB working pixels.
Only normalized SDR stand-image previews are claimed. Originals, animation,
additional pages and original high-bit-depth/HDR data remain in the source file.

Camera qualification uses only CC0 samples from raw.pixls.us. URLs, camera names,
licenses and SHA256 values are in `tests/photo_raw_manifest.json`. These images
are test inputs and are not included in the application image.
