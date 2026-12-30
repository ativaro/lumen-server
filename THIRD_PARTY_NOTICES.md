# Third-party notices — Lumen Server

Photos format processing decodes stills in the Rust backend (`image` 0.25.10 with zune-jpeg,
png, gif, tiff and image-webp, jxl-oxide 0.12.6 for JPEG XL and moxcms 0.8.1 for ICC colour;
see "Rust backend") and uses the separately executed programs ImageMagick, FFmpeg, libavif's
`avifdec` (Debian `libavif-bin` 0.11.1, BSD-2-Clause) and LibRaw's `dcraw_emu`/`raw-identify`
(LibRaw 0.22.1, LGPL 2.1, built from the supplied source). See
[versions, license texts, matching sources and replacement details](licenses/photo-formats/README.md).

The short, human-readable list of the most important projects, with thanks, is [CREDITS.md](CREDITS.md); this file is the
complete inventory.

Lumen-owned code is licensed under [AGPL-3.0-only](LICENSE). Dependencies retain their own licenses; Lumen's license does not replace them. Their installed license texts are supplied in `licenses/` and in the original package distributions.

Container base images also carry their own bundled dependency notices. Published images name their source location and revision in `licenses/SOURCE.txt`. This inventory is not a legal certification of a distributed binary bundle.

Docker services: PostgreSQL 18.7 (PostgreSQL License; the database image is an unchanged copy of the official `postgres:18.7-bookworm` image, see "PostgreSQL image" below), Caddy 2.11.9 (Apache-2.0), rest-server 0.14.0 (BSD-2-Clause); rest-server is Lumen's own build of upstream commit ad130de0 (`deploy/rest-server/Dockerfile`) whose only source change is golang.org/x/crypto v0.55.0 instead of v0.38.0 (BSD-3-Clause). Published images contain these components under their own licenses, not relicensed as Lumen. OpenCode 2.6.7 (MIT for the upstream project) is in no published image: a running server loads it, unmodified, from its makers (see below). Official sources: https://github.com/postgres/postgres, https://github.com/caddyserver/caddy, https://github.com/restic/rest-server, https://github.com/restic/restic, https://github.com/anomalyco/opencode.

whisper.cpp 1.9.4 and its GGML code use MIT; source is pinned by SHA-256 during the image build. Its miniaudio decoder offers MIT-0 or Unlicense; the unchanged license block is supplied in `licenses/whisper.cpp/miniaudio-LICENSE.txt`. The optional small-q5_1 weights derive from OpenAI Whisper (MIT), are downloaded only on administrator request and remain separate from user recordings. Source and model digests are in `server/media_models.json`; the MIT text is in `licenses/whisper.cpp/LICENSE` and `licenses/whisper-model/LICENSE`.

Speaker separation in the Audio Studio (Stimmen) uses the speaker embedding model "ResNet34-LM" of the WeSpeaker project, trained on VoxCeleb2 (`voxceleb_resnet34_LM.onnx`), © the WeSpeaker authors, licensed under Creative Commons Attribution 4.0 International (CC BY 4.0). License text: https://creativecommons.org/licenses/by/4.0/legalcode; a copy is in the source and in fully rebuilt images under `licenses/speaker-model/LICENSE`. Source: https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM, revision f0c48c298fd835726c27956a5d617bad7115627e, SHA-256 7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068 (`server/media_models.json`). Lumen uses the file unmodified; it is downloaded only on administrator request together with the speech model and runs on the bundled ONNX Runtime 1.30.0 (MIT). Speaker vectors exist only while one recording is processed and are not stored.

## PDF workshop, fonts and system libraries

The PDF workshop is part of the document reader `lumen-document` (see "Rust backend"); no Qt
runtime ships. The image supplies static Liberation 2.1.5, DejaVu 2.37 and Noto Core 20201225
fonts. Their exact Debian copyright/license notices and those of the listed system libraries
are in `licenses/debian/notices/` (`licenses/debian/packages.json` names the versions).
Generated PDFs embed the selected permitted TrueType fonts; Lumen's license does not restrict
those font licenses or rights in your own document outputs.

## Rust server updater

The separate `lumen-updater` uses the exact Rust dependencies in
[`updater/Cargo.lock`](updater/Cargo.lock). Their SPDX expressions, versions and
supplied upstream license texts are inventoried in
[`licenses/updater/index.json`](licenses/updater/index.json). These dependencies
retain their upstream licenses. The updater image also carries these texts under
`/usr/share/doc/lumen-updater`.

For device backups the updater includes a limited build of rclone v1.76.1 (MIT, https://github.com/rclone/rclone), with the entry point and pinned modules in deploy/updater-tools/rclone and license texts in licenses/updater-tools.

In a Kubernetes cluster it works with `kubectl` 1.36.2 (Apache-2.0), a security rebuild with the suffix `lumen.1` from
the source archive of https://github.com/kubernetes/kubernetes with newer `golang.org/x` modules; it is not an unmodified
upstream binary.

Its operational tools for Docker are security rebuilds of Docker CLI 29.9.3 and Compose
5.7.0 (Apache-2.0), and restic 0.19.1 (BSD-2-Clause), using Go 1.27.5. The final
image uses `scratch` and carries no Debian userspace, only the root certificate list of
Mozilla's CA programme (MPL-2.0, as packaged by Alpine; notice and text in `licenses/updater/ca-certificates/`). Exact amended locks and
build reports are in [deploy/updater-tools](deploy/updater-tools/README.md);
transitive module notices are in
[licenses/updater-tools/manifest.json](licenses/updater-tools/manifest.json).
License texts, amended locks, build information and the build recipe, which names
each upstream source archive with its checksum, also accompany the image. These builds carry the suffix `lumen.3` (Docker), `lumen.4` (Compose) or `lumen.6` (restic, with the source change
`deploy/updater-tools/restic/expect-snapshots.patch`) and are
not unmodified upstream binaries. Sources: https://github.com/docker/cli,
https://github.com/docker/compose and https://github.com/restic/restic.

## Vendored queue schema

| Package | Version | License |
|---|---|---|
| procrastinate (queue schema vendored in `rust/src/worker/procrastinate_schema.sql`, no Python package; notice in `licenses/procrastinate/`) | 3.10.0 | MIT License |

## Web runtime and fonts

| Package | Version | License |
|---|---|---|
| @bufbuild/protobuf | 1.10.1 | (Apache-2.0 AND BSD-3-Clause) |
| @floating-ui/core | 1.8.0 | MIT |
| @floating-ui/dom | 1.8.0 | MIT |
| @floating-ui/utils | 0.2.12 | MIT |
| @fontsource/dm-sans | 5.3.0 | OFL-1.1 |
| @livekit/mutex | 1.1.1 | Apache-2.0 |
| @livekit/protocol | 1.54.2 | Apache-2.0 |
| @napi-rs/canvas | 1.2.0 | MIT |
| @napi-rs/canvas-android-arm64 | 1.2.0 | MIT |
| @napi-rs/canvas-darwin-arm64 | 1.2.0 | MIT |
| @napi-rs/canvas-darwin-x64 | 1.2.0 | MIT |
| @napi-rs/canvas-linux-arm-gnueabihf | 1.2.0 | MIT |
| @napi-rs/canvas-linux-arm64-gnu | 1.2.0 | MIT |
| @napi-rs/canvas-linux-arm64-musl | 1.2.0 | MIT |
| @napi-rs/canvas-linux-riscv64-gnu | 1.2.0 | MIT |
| @napi-rs/canvas-linux-x64-gnu | 1.2.0 | MIT |
| @napi-rs/canvas-linux-x64-musl | 1.2.0 | MIT |
| @napi-rs/canvas-win32-arm64-msvc | 1.2.0 | MIT |
| @napi-rs/canvas-win32-x64-msvc | 1.2.0 | MIT |
| @tiptap/core | 3.35.0 | MIT |
| @tiptap/extension-blockquote | 3.35.0 | MIT |
| @tiptap/extension-bold | 3.35.0 | MIT |
| @tiptap/extension-bubble-menu | 3.35.0 | MIT |
| @tiptap/extension-bullet-list | 3.35.0 | MIT |
| @tiptap/extension-code | 3.35.0 | MIT |
| @tiptap/extension-code-block | 3.35.0 | MIT |
| @tiptap/extension-document | 3.35.0 | MIT |
| @tiptap/extension-dropcursor | 3.35.0 | MIT |
| @tiptap/extension-floating-menu | 3.35.0 | MIT |
| @tiptap/extension-gapcursor | 3.35.0 | MIT |
| @tiptap/extension-hard-break | 3.35.0 | MIT |
| @tiptap/extension-heading | 3.35.0 | MIT |
| @tiptap/extension-horizontal-rule | 3.35.0 | MIT |
| @tiptap/extension-italic | 3.35.0 | MIT |
| @tiptap/extension-link | 3.35.0 | MIT |
| @tiptap/extension-list | 3.35.0 | MIT |
| @tiptap/extension-list-item | 3.35.0 | MIT |
| @tiptap/extension-list-keymap | 3.35.0 | MIT |
| @tiptap/extension-ordered-list | 3.35.0 | MIT |
| @tiptap/extension-paragraph | 3.35.0 | MIT |
| @tiptap/extension-strike | 3.35.0 | MIT |
| @tiptap/extension-table | 3.35.0 | MIT |
| @tiptap/extension-task-item | 3.35.0 | MIT |
| @tiptap/extension-task-list | 3.35.0 | MIT |
| @tiptap/extension-text | 3.35.0 | MIT |
| @tiptap/extension-underline | 3.35.0 | MIT |
| @tiptap/extensions | 3.35.0 | MIT |
| @tiptap/markdown | 3.35.0 | MIT |
| @tiptap/pm | 3.35.0 | MIT |
| @tiptap/react | 3.35.0 | MIT |
| @tiptap/starter-kit | 3.35.0 | MIT |
| @types/debug | 4.1.13 | MIT |
| @types/dom-mediacapture-record | 1.0.22 | MIT |
| @types/estree | 1.0.10 | MIT |
| @types/estree-jsx | 1.0.5 | MIT |
| @types/hast | 3.0.5 | MIT |
| @types/mdast | 4.0.4 | MIT |
| @types/ms | 2.1.0 | MIT |
| @types/react | 19.3.0 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @types/sdp-transform | 2.15.0 | MIT |
| @types/unist | 3.0.3 | MIT |
| @types/use-sync-external-store | 0.0.6 | MIT |
| @ungap/structured-clone | 1.4.0 | ISC |
| @xmldom/xmldom | 0.8.15 | MIT |
| bail | 2.0.2 | MIT |
| ccount | 2.0.1 | MIT |
| character-entities | 2.0.2 | MIT |
| character-entities-html4 | 2.1.0 | MIT |
| character-entities-legacy | 3.0.0 | MIT |
| character-reference-invalid | 2.0.1 | MIT |
| comma-separated-tokens | 2.0.3 | MIT |
| csstype | 3.2.4 | MIT |
| debug | 4.4.3 | MIT |
| decode-named-character-reference | 1.3.0 | MIT |
| dequal | 2.0.3 | MIT |
| devlop | 1.1.0 | MIT |
| escape-string-regexp | 5.0.0 | MIT |
| estree-util-is-identifier-name | 3.0.0 | MIT |
| events | 3.3.0 | MIT |
| extend | 3.0.2 | MIT |
| fast-equals | 5.4.5 | MIT |
| fflate | 0.8.3 | MIT |
| hash-wasm | 4.13.0 | MIT |
| hast-util-to-jsx-runtime | 2.3.7 | MIT |
| hast-util-whitespace | 3.0.0 | MIT |
| html-url-attributes | 3.0.1 | MIT |
| inline-style-parser | 0.2.9 | MIT |
| is-alphabetical | 2.0.1 | MIT |
| is-alphanumerical | 2.0.1 | MIT |
| is-decimal | 2.0.1 | MIT |
| is-hexadecimal | 2.0.1 | MIT |
| is-plain-obj | 4.1.0 | MIT |
| jose | 6.3.1 | MIT |
| kdbxweb | 2.1.1 | MIT |
| linkifyjs | 4.4.0 | MIT |
| livekit-client | 2.26.2 | Apache-2.0 |
| livekit-client/node_modules/tslib | 2.8.1 | 0BSD |
| loglevel | 1.9.2 | MIT |
| longest-streak | 3.1.0 | MIT |
| lucide-react | 1.79.0 | ISC |
| machina | 7.0.1 | MIT |
| markdown-table | 3.1.0 | MIT |
| marked | 17.0.6 | MIT |
| mdast-util-find-and-replace | 3.0.5 | MIT |
| mdast-util-from-markdown | 2.1.0 | MIT |
| mdast-util-gfm | 3.1.0 | MIT |
| mdast-util-gfm-autolink-literal | 2.1.2 | MIT |
| mdast-util-gfm-footnote | 2.1.0 | MIT |
| mdast-util-gfm-strikethrough | 2.0.1 | MIT |
| mdast-util-gfm-table | 2.0.1 | MIT |
| mdast-util-gfm-task-list-item | 2.0.1 | MIT |
| mdast-util-mdx-expression | 2.0.1 | MIT |
| mdast-util-mdx-jsx | 3.2.2 | MIT |
| mdast-util-mdxjs-esm | 2.0.1 | MIT |
| mdast-util-phrasing | 4.1.0 | MIT |
| mdast-util-to-hast | 13.2.2 | MIT |
| mdast-util-to-markdown | 2.2.4 | MIT |
| mdast-util-to-string | 4.0.0 | MIT |
| micromark | 4.0.3 | MIT |
| micromark-core-commonmark | 2.0.4 | MIT |
| micromark-extension-gfm | 3.0.0 | MIT |
| micromark-extension-gfm-autolink-literal | 2.1.0 | MIT |
| micromark-extension-gfm-footnote | 2.1.0 | MIT |
| micromark-extension-gfm-strikethrough | 2.1.0 | MIT |
| micromark-extension-gfm-table | 2.1.2 | MIT |
| micromark-extension-gfm-tagfilter | 2.0.0 | MIT |
| micromark-extension-gfm-task-list-item | 2.1.0 | MIT |
| micromark-factory-destination | 2.0.1 | MIT |
| micromark-factory-label | 2.0.1 | MIT |
| micromark-factory-space | 2.1.0 | MIT |
| micromark-factory-title | 2.0.1 | MIT |
| micromark-factory-whitespace | 2.0.1 | MIT |
| micromark-util-character | 2.1.1 | MIT |
| micromark-util-chunked | 2.0.1 | MIT |
| micromark-util-classify-character | 2.0.1 | MIT |
| micromark-util-combine-extensions | 2.0.1 | MIT |
| micromark-util-decode-numeric-character-reference | 2.0.2 | MIT |
| micromark-util-decode-string | 2.0.1 | MIT |
| micromark-util-edit-map | 1.0.0 | MIT |
| micromark-util-encode | 2.0.1 | MIT |
| micromark-util-html-tag-name | 2.0.1 | MIT |
| micromark-util-normalize-identifier | 2.0.1 | MIT |
| micromark-util-resolve-all | 2.0.1 | MIT |
| micromark-util-sanitize-uri | 2.0.1 | MIT |
| micromark-util-subtokenize | 2.1.0 | MIT |
| micromark-util-symbol | 2.0.1 | MIT |
| micromark-util-types | 2.0.3 | MIT |
| ms | 2.1.3 | MIT |
| orderedmap | 2.1.1 | MIT |
| parse-entities | 4.0.2 | MIT |
| parse-entities/node_modules/@types/unist | 2.0.11 | MIT |
| pdfjs-dist | 6.5.438 | Apache-2.0 |
| property-information | 7.2.0 | MIT |
| prosemirror-changeset | 2.4.6 | MIT |
| prosemirror-commands | 1.7.2 | MIT |
| prosemirror-dropcursor | 1.8.4 | MIT |
| prosemirror-gapcursor | 1.4.1 | MIT |
| prosemirror-history | 1.5.2 | MIT |
| prosemirror-inputrules | 1.7.0 | MIT |
| prosemirror-keymap | 1.2.3 | MIT |
| prosemirror-model | 1.25.13 | MIT |
| prosemirror-schema-list | 1.6.1 | MIT |
| prosemirror-state | 1.4.4 | MIT |
| prosemirror-tables | 1.8.5 | MIT |
| prosemirror-transform | 1.12.7 | MIT |
| prosemirror-view | 1.44.0 | MIT |
| qrcode-generator | 2.0.4 | MIT |
| react | 19.3.1 | MIT |
| react-dom | 19.3.1 | MIT |
| react-markdown | 10.1.0 | MIT |
| remark-gfm | 4.0.1 | MIT |
| remark-parse | 11.0.0 | MIT |
| remark-rehype | 11.1.2 | MIT |
| remark-stringify | 11.0.0 | MIT |
| rope-sequence | 1.3.4 | MIT |
| rxjs | 7.8.2 | Apache-2.0 |
| scheduler | 0.28.0 | MIT |
| sdp | 3.2.3 | MIT |
| sdp-transform | 2.15.0 | MIT |
| space-separated-tokens | 2.0.2 | MIT |
| stringify-entities | 4.0.5 | MIT |
| style-to-object | 2.0.2 | MIT |
| trim-lines | 3.0.1 | MIT |
| trough | 2.2.0 | MIT |
| tslib | 2.9.1 | 0BSD |
| typed-emitter | 2.1.0 | MIT |
| unified | 11.0.5 | MIT |
| unist-util-is | 6.0.1 | MIT |
| unist-util-position | 5.0.0 | MIT |
| unist-util-stringify-position | 4.0.0 | MIT |
| unist-util-visit | 5.2.0 | MIT |
| unist-util-visit-parents | 6.1.0 | MIT |
| use-sync-external-store | 1.7.0 | MIT |
| vfile | 6.0.3 | MIT |
| vfile-message | 4.0.4 | MIT |
| w3c-keyname | 2.2.8 | MIT |
| webrtc-adapter | 9.0.6 | BSD-3-Clause |
| zwitch | 2.0.4 | MIT |

## Lumen artwork and native connector

`web/public/alpenlicht.png` is the existing Lumen Alpenlicht illustration
for Lumen Desktop. It is copied unchanged
from `desktop/wallpapers/LumenAlpenlicht/contents/images/1672x941.png` in the
Lumen repository; Lumen's license and any earlier applicable MIT grants apply. See [CREDITS.md](CREDITS.md).

The optional desktop pairing dialog uses the existing Lumen Desktop PySide6/Qt
runtime. Its upstream LGPL/GPL/commercial terms and replacement/debugging rights
remain unchanged. No Qt library is vendored into this server repository.

## Optional native speech synthesis

`llama.cpp b11433` is built from hash-pinned upstream source (MIT); its compiler
flags and archive digest are in `deploy/Dockerfile`, `deploy/fetch_voice.py` and
`server/media_models.json`. Original notices for llama.cpp, nlohmann/json, cpp-httplib,
hash utilities, stb, miniaudio, subprocess and llamafile are retained under
`licenses/llama.cpp/`. No OpenMP, GPU toolkit or Qwen Python dependency is added.

The optional Qwen3-TTS-12Hz-1.7B-Base model is Apache-2.0, published by Qwen:
https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base
Original license: `licenses/qwen3-tts/LICENSE`. Lumen downloads the ggml-org GGUF
Q4_K_M backbone / Q8_0 projector conversion at immutable revision
`ca27d74bc954b73dadab5b71ca265d87fc861a7c`; exact lengths and SHA-256 digests are in
`server/media_models.json`. These are quantized conversions of the upstream weights;
Lumen does not modify weights or bundle personal voice recordings. The model is
installed separately by the administrator, not part of the runtime image.

## Synthetic reference voices

`rust/src/podcast/host-a.wav` and `rust/src/podcast/host-b.wav` are two short mono recordings (22.05 kHz, 16 bit) that the
backend embeds and hands to the optional Qwen3-TTS synthesis above as fixed voice references for narration with several speakers. They are
synthetic reference speech generated with eSpeak NG, voices `en+m3` and `en+f3`. eSpeak NG is licensed GPL-3.0-or-later;
source: https://github.com/espeak-ng/espeak-ng. This repository contains only the two generated audio files, not the eSpeak NG
program or its source, and nothing from it is downloaded or linked at build or run time.

## Browser Vault

KdbxWeb 2.1.1 (MIT), hash-wasm 4.13.0 (MIT; Argon2 derived from Go crypto,
BSD-3-Clause; BLAKE2b chosen under CC0), fflate 0.8.3 (MIT), and
@xmldom/xmldom 0.8.15 (MIT) are pinned in the browser lockfile. Their notices
are supplied under `licenses/web/`. Sources: https://github.com/keeweb/kdbxweb,
https://github.com/Daninet/hash-wasm, https://github.com/101arrowz/fflate,
https://github.com/xmldom/xmldom, https://github.com/golang/crypto.

The reviewed build patch `web/scripts/vault-library.mjs` corrects KdbxWeb's
header terminator and excludes its legacy Salsa20 implementation, whose
upstream source explicitly has no declared license. That implementation is
not distributed in the browser bundle. Lumen's browser supports KDBX4 with
Argon2 and ChaCha20 protected fields; old Salsa20-protected files are rejected.
Dependency bytes and patch output are SHA-256 checked before each build.
No GPL/AGPL dependency was added for this feature.

## Photo processing

The offline `lumen-media` command makes JPEG/PNG thumbnails. The isolated Rust raster process reads photo and video metadata with
`nom-exif` 3.8.3 (MIT, see `licenses/media-tools/nom-exif-LICENSE`).

Linked dependencies: Go 1.27.5 standard library (BSD-3-Clause),
`github.com/disintegration/imaging` v1.6.2 (MIT),
and `golang.org/x/image` v0.45.0 (BSD-3-Clause). Exact modules and checksums
are in `media-tools/go.mod` and `go.sum`; original notices are supplied in
`licenses/media-tools/`. The builder image is pinned in `deploy/Dockerfile`.

## Optional local memory search

The opt-in multilingual MiniLM model and its CPU runtime are pinned, verified
and installed separately by the native installer. Original model card, Apache-2.0
license and notice are included in rust/assets/memory-runtime/. The model runs in
Lumen's native worker, which loads the unmodified ONNX Runtime 1.30.0 library (MIT)
taken from the pinned onnxruntime wheel; its original LICENSE and
ThirdPartyNotices.txt are installed next to it in the bundle's runtime/ directory.
No Python environment is installed. No model weights, runtime binaries or personal
memory contents are included in this repository.

## Local Lumen Fotos discovery

- Photo analysis and the photo editing models are the separate program
  `lumen-photo-ai` (`rust/photo-ai`). Its locked crates
  and their original notice texts are in `licenses/photo-ai/manifest.json`.
- dlib 20.0.1: Boost Software License 1.0, compiled into `lumen-photo-ai` from the
  unchanged source archive named in `licenses/photos/dlib-provenance.json`.
  Davis King's 5-point landmark and face ResNet v1 weights: upstream
  CC0/public-domain statement, frozen at
  `fd81b6308a6a73d4ce08859eb2f4b628a21e27a2`. License/model provenance copied into
  `licenses/photos/`; the restricted 68-point weights are not included.
- ONNX Runtime 1.30.0: MIT. The unmodified library from the pinned onnxruntime
  wheel is installed at `/opt/onnxruntime` with its original LICENSE and
  ThirdPartyNotices.txt; the license text is also at
  `licenses/photos/onnxruntime-LICENSE`.
- Google's [SigLIP 2 B/16-224](https://huggingface.co/google/siglip2-base-patch16-224)
  supplies the category and search features. The Apache-2.0 model card for the [ONNX Community
  conversion](https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/tree/dedd1e35000301332db9d8d769b3c0f9d5af72ad)
  and the license text are in `licenses/photos/siglip2-model-card.md` and
  `licenses/photos/Apache-2.0.txt`. The ONNX vision file ships unchanged. During
  preparation, Lumen encodes ten English descriptions with the text model and
  tokenizer from that same revision. Lumen modified the text model for search.
  Both `text_model_n8b32.onnx` (8-bit weights in blocks of 32, new embedding input)
  and `token_table.bin` (the extracted word table with 8-bit rows) are modified
  files. The tokenizer is unchanged. Source sizes, paths and SHA-256 sums are in
  `deploy/fetch_photo_models.py`. Published images use the fixed state listed
  in `deploy/photo-models.sha256`.
- Only the editing models below need Python during the build. CPU PyTorch, ONNX
  and their dependencies are pinned in `deploy/photo-export-requirements-hashed.txt`.
  The final photo runtime runs offline.

## Offline photo locality names

GeoNames cities1000 snapshot, retrieved 2026-10-09, CC BY 4.0. Lumen reduces
the upstream TSV to identifier, name, country and coordinates and distributes
the compressed result in `server/photo-data/cities1000.json.gz` (171174 places).
Source: https://download.geonames.org/export/dump/cities1000.zip. Upstream README
and full license are retained in `licenses/geonames/`. Reproduction and original
ZIP SHA256 are recorded in `deploy/build_photo_places.py`.
These names describe nearby localities, not addresses or verified boundaries.

## World map

`web/public/photos-world.svg` (the world map of the photo places view) is drawn from the 1:110m Natural Earth
atlas, which is in the public domain; Natural Earth asks for no credit
(https://www.naturalearthdata.com/about/terms-of-use/).

## Local photo editing models

- BiRefNet_lite (Bilateral Reference for High-Resolution Dichotomous Image Segmentation;
  Peng Zheng, Dehong Gao, Deng-Ping Fan, Li Liu, Jorma Laaksonen, Wanli Ouyang and
  Nicu Sebe), MIT. The authors' ONNX file `onnx/model.onnx` (224005088 bytes, SHA-256
  `5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333`) from
  https://huggingface.co/onnx-community/BiRefNet_lite-ONNX at revision
  `de15b22ba131738a16dff04aab8bdf8dc32e3ac1`. The code and the models are released under
  the MIT License, "Copyright (c) 2024 ZhengPeng"; the license text of
  https://github.com/ZhengPeng7/BiRefNet at commit `7982911c8eaf343995f73bf7d73f48a9a0e4fef6`
  is retained unchanged at `licenses/photo-edit/BiRefNet-LICENSE` (SHA-256
  `92a7089e0915fc32bc40067560b398f1e6a7a5958abd7d04eda393629a5acefb`), and the model card of
  the ONNX repository (`license: mit`) at `licenses/photo-edit/BiRefNet_lite-ONNX-model-card.md`.
  The base model is https://huggingface.co/ZhengPeng7/BiRefNet_lite. The image build rewrites the file
  (`deploy/convert_photo_edit.py`): the weights and every other node stay, and each of its
  20 deformable convolutions, which the file spells out in about 120 nodes each, becomes
  one node of the ONNX operator `DeformConv` (opset 19) with the same offsets, modulation
  and weights. No other BiRefNet weights are included. The card does not describe the
  training data.
- Real-ESRGAN SRVGGNetCompact from
  https://github.com/xinntao/Real-ESRGAN, revision
  `a4abfb2979a7bbff3f69f58f58ae324608821e27`, BSD-3-Clause. The official v0.2.5.0
  general-x4v3 and general-wdn-x4v3 release weights are pinned by SHA256.
  The unused BasicSR registry wiring is removed from the architecture copy.
  Qualcomm's model distribution also identifies this trained model as BSD-3-Clause:
  https://huggingface.co/qualcomm/Real-ESRGAN-General-x4v3/blob/main/LICENSE.
- Licenses and the model card are retained in `licenses/photo-edit/` (`BiRefNet-LICENSE`, `Real-ESRGAN-LICENSE`); exact file
  sizes, download sources and hashes are in `deploy/fetch_photo_edit_models.py`. The
  image build exports the Real-ESRGAN network with its weights to ONNX
  (`deploy/convert_photo_edit.py`: `realesr.onnx` with the parameters of both
  checkpoints) and rewrites BiRefNet_lite into `birefnet-lite.onnx` as described above.
  The image carries these two files, not the checkpoint files, the authors' ONNX file or
  the architecture sources. They run in `lumen-photo-ai` on ONNX Runtime. No model
  downloading at runtime.

## Local text recognition

Tesseract OCR (Apache-2.0) runs locally with the official trained data (Apache-2.0,
Debian source package tesseract-lang) of the languages in `server/text_languages.txt`
and the script data `osd`. Documentation: https://tesseract-ocr.github.io/tessdoc/.
They come from Debian bookworm (engine 5.3.0-2, language data 1:4.1.0-2); package
copyright and dependency notices remain in the container's /usr/share/doc/.
Leptonica and image codec libraries are supplied by Debian.
No OCR service or runtime language download is used.

- qrcode-generator 2.0.4 — MIT; local QR rendering for mobile login. License: licenses/qrcode-generator/LICENSE.

## Native Skill runtime: ripgrep

The server image includes Debian bookworm ripgrep 13.0.0-4+b2 for OpenCode Skill loading.
Its package copyright and complete license notices are installed at
`/usr/share/doc/ripgrep/copyright`; upstream: https://github.com/BurntSushi/ripgrep.
No first-run download or sandbox permission expansion is required.

## Browser of Lumen's computer

The code runtime image includes Debian bookworm `chromium-headless-shell` and `chromium-common`
(security updates; Chromium is BSD-3-Clause with many third-party parts) and the Debian libraries and
fonts they depend on. Their complete copyright and license notices are installed at
`/usr/share/doc/<package>/copyright`; exact versions are in
`/usr/local/share/lumen/os-packages.txt`. Source: https://sources.debian.org/src/chromium/.

## Notes visual editor

Tiptap / ProseMirror and their Markdown dependencies are bundled locally; their versions are in "Web runtime and fonts" above. Upstream: https://github.com/ueberdosis/tiptap and https://prosemirror.net/. Original license texts are retained under `licenses/web/`.

## OpenCode 2.6.7 for Linux x64

The published images do not contain OpenCode. A running server downloads the unmodified
[baseline executable](https://github.com/anomalyco/opencode/releases/tag/v2.6.7) from its makers'
release on GitHub into its own data folder, checks size and checksum against
[the pin](deploy/engine/upstream.json) and starts it from there; their terms apply to it.
An API or Code image you build yourself from the recipes contains the executable.
The [upstream project](https://github.com/anomalyco/opencode/tree/e78283a2217c8c7501c5b45a4687ab1781f8e8c2)
is covered by the [MIT license](licenses/opencode/OpenCode-LICENSE).
This does not assign that license to embedded dependencies.
The build verifies the archive, executable, reported version and notice inventory.
See [pinned inputs](deploy/engine/upstream.json) and, in an image built from source,
the receipt in `/app/licenses/opencode/build/receipt.json`. The upstream lock lists
@modelcontextprotocol/sdk 1.32.2. Lumen installs no separate OpenCode plugin SDK.

**One part is not freely licensed:** the Claude Agent SDK, described below.

[Bundled license inventory](licenses/opencode/manifest.json) includes 600 npm dependency entries,
277 Rust crates of the web interface, the Rune and PsychoScript sources, the grammars named below and
references to the runtime notices. This conservative list includes optional, platform-specific and development packages;
37 entries of the earlier list are no longer reached from the program's dependencies and are
marked so. An entry alone does not establish that its code executes. Where a package or crate ships
no license file, its entry says where the text comes from: the same repository, a sibling package,
or the standard Apache-2.0 text for a dual-licensed crate.
`@opentui/core` carries compiled tree-sitter grammars (JavaScript, Markdown, TypeScript, Zig) and
nvim-treesitter queries; their license texts are inventory entries of their own.
Bun 1.4.4 includes WebKit and TinyCC components. See [Bun notices](licenses/opencode/Bun-LICENSE.md),
[JavaScriptCore](licenses/opencode/JavaScriptCore-COPYING.LIB),
[TinyCC](licenses/opencode/tinycc-COPYING), [ripgrep](licenses/opencode/ripgrep-LICENSE-MIT),
[models.dev](licenses/models.dev/LICENSE) and the [source offer](licenses/SOURCE-OFFER.txt).

### Terminal library (LGPL parts)

The native OpenTUI library inside the program links FFmpeg 9.0.2 statically, under the
[GNU Lesser General Public License, version 2.1 or later](licenses/opencode/246041b6ecf9bc32d718a62c57877c78b5eb397b6467e74ed7ae2626ab189c30.txt), and zlib 1.3.2
([OpenTUI's statement](licenses/opencode/aac99b4cb876a54b3e17234dcbd186bd54289f84457205776f0f3040c28fd023.txt), with the source addresses). The inventory entry
`@opentui/core-linux-x64` also holds the texts for Ghostty, Yoga, uucode, lcms2, libwebp, stb, Wuffs,
miniaudio and parts of the Zig and LLVM runtimes.

### Web interface in the executable

The executable carries OpenCode's web interface, built from Rust to WebAssembly with Rune and
PsychoScript. According to the build scripts of this revision the whole web output is embedded except
precompressed copies and source maps; this was not checked against the executable.
[Upstream's notices](licenses/opencode/bb18cd37057e6f493df9d825f6509c790f20d9175ad1bebd3522292b7c3c16c3.txt) are kept verbatim, with the
[license of the desktop tree](licenses/opencode/b1fe69afe2f6fe0884efc8936dab69bbdf3a319b3828a965ee1304fbd6a60021.txt). They cover the whole desktop application; parts such
as its office preview fonts and engines are not among the files the web build stages.

- Fonts: [Inter](licenses/opencode/262481e844521b326f5ecd053e59b98c8b2da78c8ee1bdbb6e8174305e54935a.txt), [CommitMono](licenses/opencode/005e08f22d472be5139dcaf876dbed7ce8f17a501cd180c3259ad2aaf27237fe.txt) and
  [OpenMono](licenses/opencode/a204a2f4247ebb39ea25aeca239becfc8738b72e77f965beb16688d8469bd5ac.txt) under the SIL Open Font License 1.1, inside Rune also
  [IBM Plex Mono](licenses/opencode/7e6b2818edbd8f6a01ae80641cc8f16a51080d08fb4e532be3a0b6f74adb07da.txt). Formulas use the KaTeX fonts
  ([OFL 1.1](licenses/opencode/f19c674290e5dc79f02e8efe16139ab56a06a7128876f5b1579ffd0db5bc897e.txt)).
- OpenMono carries Nerd Fonts icon sets (MIT, Apache-2.0, OFL 1.1, Unlicense and CC BY 4.0; among the
  CC BY 4.0 icons are Codicons by Microsoft Corporation and Font Awesome by Fonticons, Inc.). Upstream's
  copy of their license texts is cut off at its start; the [license file of Nerd Fonts 3.5.1](licenses/opencode/1f6ad4edae6479aaace3112ede5279a23284ae54b2a34db66357aef5f64df160.txt)
  stands in for that part.
- Spelling dictionary en_US (SCOWL, distributed by wooorm/dictionaries),
  [full license file](licenses/opencode/2a7e8d8ae9e8facc84818546ae2a8d83aec5e9c80a675ff789acd1c338b53b3d.txt): Copyright 2000-2018 by Kevin
  Atkinson; Copyright 2016 by Benjamin Titze; Copyright 1993, Geoff Kuenning (Ispell, BSD); WordNet 1.6
  Copyright 1997 by Princeton University; and the UK Advanced Cryptics Dictionary:

  > Copyright (c) J Ross Beresford 1993-1999. All Rights Reserved.
  > The following restriction is placed on the use of this publication: if The UK Advanced Cryptics
  > Dictionary is used in a software package or redistributed in any form, the copyright notice must be
  > prominently displayed and the text of this document must be included verbatim. There are no other
  > restrictions: I would like to see the list distributed as widely as possible.

- The 45 sounds and the file type, provider and application icons of the web interface carry no
  statement of their own in the source tree; only the license of the tree covers them.
- JPEG: the lockfile of the web interface holds `jpeg-encoder`; this software is based in part on the work
  of the Independent JPEG Group.
- MPL-2.0: the spell checking module contains [spellbook 0.4.2](https://crates.io/crates/spellbook/0.4.2),
  used unmodified; its source is at that address. Upstream names further crates under this license;
  no lockfile of this web interface holds them. Rune's `rune-avif-parse`, `rune-hunspell` and `rune-spell`
  are declared MIT and Rune's changelog calls the first two its own replacements. Their source comments name
  avif-parse and spellbook as the behaviour being matched; they carry no MPL header or note of derivation, and
  a line comparison of the first two with those projects found only trivial lines in common.
- Audio: Rune's own `rune-audio` replaced symphonia and opuscule. The range decoder of its Opus decoder
  names libopus as the model it matches bit for bit; the Rune entry of the inventory carries
  [libopus's license text](licenses/opencode/01e1167d54a096d123cf6dfbbeb19587278845c6481d2d66d545669846079551.txt).
  Among the npm entries, lightningcss 1.33.0 and its two Linux bindings are MPL-2.0
  ([source](https://github.com/parcel-bundler/lightningcss)); the program's dependencies no longer reach them.

### Claude Agent SDK: not a free license

The executable of 2.6.7 carries the identifiers of the Claude Agent SDK (the lockfile lists 0.3.301).
Its use is subject to [Anthropic's commercial terms](https://www.anthropic.com/legal/commercial-terms),
which are not a free-software license. The Linux native package is an optional dependency; its
inclusion has not been confirmed. The inventory marks both entries with `"free": false`, and the two
SDK rows link to the corresponding upstream terms. That is why the published images come without the
program.

For packages without an individual notice, the table identifies the repository license or standard
license text and the author listed in the package metadata, where available. Generic texts
are not package-specific copyright notices. Whoever passes on an image that contains the
executable has to review those notices, SDK terms and corresponding sources first.

| Package | Version | License | Author in metadata | Source | Reference |
|---|---|---|---|---|---|
| @anthropic-ai/claude-agent-sdk | 0.3.301 | SEE LICENSE IN README.md | Anthropic | [package](https://registry.npmjs.org/@anthropic-ai/claude-agent-sdk/-/claude-agent-sdk-0.3.301.tgz) | [SDK terms](licenses/opencode/728158fd1037143fad6907e8fa34804177e598b7326519503fe83cafdef849e6.txt) |
| @anthropic-ai/claude-agent-sdk-linux-x64 | 0.3.301 | SEE LICENSE IN LICENSE.md | No author in package metadata | [package](https://registry.npmjs.org/@anthropic-ai/claude-agent-sdk-linux-x64/-/claude-agent-sdk-linux-x64-0.3.301.tgz) | [SDK terms](licenses/opencode/728158fd1037143fad6907e8fa34804177e598b7326519503fe83cafdef849e6.txt) |
| @aws-sdk/credential-provider-http | 3.972.71 | Apache-2.0 | AWS SDK for JavaScript Team | [package](https://registry.npmjs.org/@aws-sdk/credential-provider-http/-/credential-provider-http-3.972.71.tgz) | [Repository license](licenses/opencode/edea91454b811f127fbdea3d86f378f6719bd372ed440abf82b232f6fca06c3d.txt) |
| @aws-sdk/credential-provider-login | 3.972.76 | Apache-2.0 | AWS SDK for JavaScript Team | [package](https://registry.npmjs.org/@aws-sdk/credential-provider-login/-/credential-provider-login-3.972.76.tgz) | [Repository license](licenses/opencode/edea91454b811f127fbdea3d86f378f6719bd372ed440abf82b232f6fca06c3d.txt) |
| @aws-sdk/nested-clients | 3.997.43 | Apache-2.0 | AWS SDK for JavaScript Team | [package](https://registry.npmjs.org/@aws-sdk/nested-clients/-/nested-clients-3.997.43.tgz) | [Repository license](licenses/opencode/edea91454b811f127fbdea3d86f378f6719bd372ed440abf82b232f6fca06c3d.txt) |
| @napi-rs/lzma-linux-x64-gnu | 1.5.1 | MIT | No author in package metadata | [package](https://registry.npmjs.org/@napi-rs/lzma-linux-x64-gnu/-/lzma-linux-x64-gnu-1.5.1.tgz) | [Declared license text](licenses/opencode/d040359701c01996a017d5c515678929cd1b0625e64cb86db44025fbb6cdf1fc.txt) |
| @npmcli/agent | 4.0.2 | ISC | GitHub Inc. | [package](https://registry.npmjs.org/@npmcli/agent/-/agent-4.0.2.tgz) | [Declared license text](licenses/opencode/029bf3ac760fb93537ed330e9f65dd4850ff1e1a3df5bc966d06609b7b58b482.txt) |
| @solidjs/meta | 0.29.4 | MIT | Ryan Carniato | [package](https://registry.npmjs.org/@solidjs/meta/-/meta-0.29.4.tgz) | [Declared license text](licenses/opencode/d040359701c01996a017d5c515678929cd1b0625e64cb86db44025fbb6cdf1fc.txt) |
| spdx-license-ids | 3.0.23 | CC0-1.0 | Shinnosuke Watanabe | [package](https://registry.npmjs.org/spdx-license-ids/-/spdx-license-ids-3.0.23.tgz) | [Declared license text](licenses/opencode/a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499.txt) |
| vite-plugin-solid | 2.11.10 | MIT | Alexandre Mouton-Brady | [package](https://registry.npmjs.org/vite-plugin-solid/-/vite-plugin-solid-2.11.10.tgz) | [Declared license text](licenses/opencode/d040359701c01996a017d5c515678929cd1b0625e64cb86db44025fbb6cdf1fc.txt) |

## Other programs in the images

- Node.js 24.22.3 (code image): MIT, with the licenses of everything it links in
  `licenses/node/LICENSE` of that image. npm 11.21.3 (Artistic-2.0) with tar 8.1.8 (BlueOak-1.0.0).
  The Lumen build adapts npm, pacote, libnpmdiff and node-gyp to tar 8 in
  `deploy/code-runtime/npm-tar8.patch`. The matching dependency ranges in
  `deploy/code-runtime/npm-glob.patch` use glob 14.0.9, minimatch 11.0.13,
  path-scurry 3.0.3 and @isaacs/nonrecursive-glob-match 1.1.0 (BlueOak-1.0.0).
  The archives are pinned in `deploy/code-runtime/npm-packages.txt`. Each package includes its license.
- Caddy 2.11.9 (web image), rebuilt from its upstream main.go with the dependency locks in `deploy/caddy/`: Apache-2.0, Copyright 2015 Matthew Holt and The Caddy
  Authors; license text in `notices/caddy/LICENSE` of that image. The notices of
  the Go modules inside Caddy's program (build information of the program, Go 1.27.5) are inventoried with their license texts in
  `licenses/caddy/manifest.json`.
- rest-server (backup image): its license, Go's and those of the modules compiled
  into the program are in `/usr/share/licenses/rest-server/` of that image.
- Alpine (web and backup image) and Debian packages keep their own licenses; the
  common license texts are in `notices/common/` of the web image,
  `/usr/share/licenses/common/` of the backup image and
  `/usr/share/common-licenses/` of the Debian-based images.
- Python 3.14.10 (code image only; the API image carries no Python): PSF License
  Version 2, text in `/usr/local/lib/python3.14/LICENSE.txt` of that image. pip 26.3.1 (MIT) is built for
  Python 3.14 without the obsolete pkg_resources backend. pip and the
  packages it bundles keep their notices in their `.dist-info` folders.
- Debian packages of the code image beside Python: git, GCC 12 and its toolchain (binutils, make,
  build-essential), curl, OpenSSH client, ripgrep and libseccomp2. Their copyright files are
  in `/usr/share/doc/<package>/copyright` of that image.
- FFmpeg (API image): the Debian build with its GPL components (x264, x265 and others). Lumen
  starts it as a separate program and links none of its libraries. Its Debian packages and
  dependencies keep their copyright files in `/usr/share/doc/<package>/copyright`.
- GPL, LGPL and MPL components of the images (Debian and Alpine packages, FFmpeg with
  x264/x265, LibRaw, the Bun runtime parts and others): the complete corresponding source code is
  offered as described in [`licenses/SOURCE-OFFER.txt`](licenses/SOURCE-OFFER.txt); the source
  packages of a release are made with `deploy/container_release.py sources`.

## PostgreSQL image

The database service is an unchanged copy of the official Docker image `postgres:18.7-bookworm`
(digest pinned in `deploy/container_release.py`). It contains Debian 12 packages (copyright files in
`/usr/share/doc/<package>/copyright`, common license texts in `/usr/share/common-licenses/`), PostgreSQL 18.7
from the PostgreSQL Global Development Group's Debian archive (PostgreSQL License) and the helper programs
`gosu` 1.20 (Apache-2.0; Go 1.24.6 standard library BSD-3-Clause, `github.com/moby/sys/user` v0.4.1
Apache-2.0, `golang.org/x/sys` v0.1.0 BSD-3-Clause) and Docker's entry-point scripts. These components keep
their own licenses; the source packages of its GPL, LGPL and MPL parts are part of the source offer above.

## LiveKit server

The meeting service `lumen-meet` of a Docker installation is an unchanged copy of the official image
`livekit/livekit-server:v1.13.11` (digest pinned in `deploy/container/compose.yaml`; Apache-2.0, Copyright LiveKit, Inc.,
https://github.com/livekit/livekit, license text in `licenses/livekit/LICENSE`). The Go modules inside its program (build
information of the program, Go 1.27.3, BSD-3-Clause) are inventoried with their license texts in
`licenses/livekit/manifest.json`; those it shares with Caddy or the update service stand in `licenses/caddy/manifest.json`
and `licenses/updater-tools/manifest.json`. Five of them are MPL-2.0 and used unchanged, their source is
https://github.com/hashicorp/go-cleanhttp (v0.5.2), https://github.com/hashicorp/go-retryablehttp (v0.7.8),
https://github.com/hashicorp/go-version (v1.9.0) and https://github.com/hashicorp/golang-lru (v1.0.2 and v2.0.7). The source packages of the GPL, LGPL and MPL parts of its base system
are part of the source offer above.

## Rust backend

The separately built Rust foundation uses Axum 0.8.9 (MIT), Tokio 1.54.1 (MIT),
SQLx 0.9.1, SHA-2 0.11.1 and UUID 1.29.3 (MIT OR Apache-2.0), and Subtle 2.6.1
(BSD-3-Clause). Serde 1.0.229 and Serde JSON 1.0.154 (MIT OR Apache-2.0)
serialize API responses. UUID v5 uses sha1_smol 1.0.1 (MIT OR Apache-2.0)
to preserve existing result identifiers; content integrity uses SHA-256.
File reading adds Object Store 0.14.2 (MIT OR Apache-2.0), Reqwest 0.13.5
(MIT OR Apache-2.0), Rustls 0.23.46 (Apache-2.0 OR ISC OR MIT), ring 0.17.14
(Apache-2.0 AND ISC), rustix 1.1.6 (Apache-2.0 OR Apache-2.0 WITH
LLVM-exception OR MIT), and Fernet 0.2.2 (MPL-2.0). The unmodified Fernet source
archive is included at `licenses/rust/sources/fernet-0.2.2.crate`; its license
applies to those files. Base64, percent-encoding, tempfile and tokio-stream
retain their original notices and exact resolved versions in the manifest.
Exact resolved versions, declared expressions and original notice texts
are supplied in `licenses/rust/manifest.json` and the referenced files. The
document reader `lumen-document` is built from the document core of the Lumen
desktop (`rust/shared/document-core`) with its own lock; its dependencies (all MIT,
Apache-2.0, BSD, Zlib, 0BSD, Unicode-3.0 or Unlicense alternatives) and their
original notice texts are supplied in `licenses/document-core/manifest.json`. Rust
standard-library notices are copied from the pinned Rust 1.100.0 build image.
Lumen's license does not replace any of these third-party licenses.

Notes cache revocation enables SQLx's minimal `sqlite-bundled` feature, using
libsqlite3-sys 0.40.0 and SQLite 3.54.1. SQLite's source is in
the public domain (the original notice is in the bundled sqlite3.h/sqlite3.c);
the Rust binding retains its MIT license. Dynamic extension-loading features
are not enabled. Existing cache databases and their journaling remain in place.

Native Notes tag processing uses Saphyr Parser 0.4.0 (MIT OR Apache-2.0),
Caseless 0.2.2 (MIT), and Unicode Normalization 0.1.24 (MIT OR Apache-2.0).
Unicode 16 matches the existing Notes identity contract; the generated word/digit/wide ranges of the
memory search shared with the desktop (`rust/shared/memory/src/unicode_data.rs`) and the persona's
printability ranges (`rust/shared/persona/src/printable.rs`) are derived from that version, not the
compiler's newer Unicode tables.
Original package notices and the Unicode License V3 are included in the Rust
manifest. The Unicode license also applies to those generated property ranges.

Notes capture uses Speedate 0.18.0 (MIT). Its original license and the notices
for lexical number parsing are included in the Rust manifest.

Opaque photo-key envelopes use RustCrypto PKCS#1 0.8.0, SPKI 0.8.1 and DER 0.8.3
(MIT OR Apache-2.0) to parse public-key formats. Original notices and exact
lockfile versions are included in `licenses/rust/manifest.json`.

Local photo-place data is decompressed by flate2 1.1.11 (MIT OR Apache-2.0),
miniz_oxide 0.9.1 (MIT OR Zlib OR Apache-2.0), crc32fast 1.5.6, adler2 2.0.1
and simd-adler32 0.3.10. Exact original notices are in `licenses/rust/manifest.json`.

The native memory encoder uses ort 2.0.0-rc.15 (MIT OR Apache-2.0, `load-dynamic`:
no ONNX Runtime binary is downloaded or linked at build time) and tokenizers 0.23.2
(Apache-2.0, with fancy-regex instead of the Oniguruma C library). Their resolved
dependencies carry only MIT, Apache-2.0, ISC or Zlib terms; exact versions and
original notices are included in the Rust manifest.

Photo rasters use image 0.25.10 (MIT OR Apache-2.0) with zune-jpeg 0.5.15 (MIT OR
Apache-2.0 OR Zlib), png 0.18.1, gif 0.14.2, tiff 0.11.3 and image-webp 0.2.4 (MIT OR
Apache-2.0), jxl-oxide 0.12.6 (MIT OR Apache-2.0) for JPEG XL and moxcms 0.8.1
(BSD-3-Clause OR Apache-2.0) for ICC profiles. Their resolved dependencies carry only MIT,
Apache-2.0, BSD, Zlib, 0BSD or Unlicense terms; exact versions and original notices are
included in the Rust manifest.

The native Code project runtime reads and writes project archives with tar 0.4.46
(MIT OR Apache-2.0) and filetime 0.2.30 (MIT OR Apache-2.0); their original
notices are included in `licenses/rust/manifest.json`.

The program Lumen uploads to SSH build machines, `lumen-code-agent` (`rust/code-agent`,
its own lock), is linked statically for Linux on x86_64 and aarch64. Its locked crates
(all MIT, Apache-2.0, BSD, ISC, Unicode-3.0 or Unlicense alternatives) include Rustls
0.23.46 with its ring 0.17.14 provider (Apache-2.0 AND ISC), as in the Rust backend;
their original notice texts are in `licenses/code-agent/manifest.json`.
It contains musl libc 1.2.5 (MIT) from the Rust musl targets; its COPYRIGHT is
`licenses/code-agent/musl-COPYRIGHT`. LLVM's libunwind from the same targets is
Apache-2.0 WITH LLVM-exception (Rust standard-library notices).

The program of an Außenposten, `lumen-outpost` (`rust/outpost`, its own lock), is linked
statically for Linux on x86_64 and aarch64 in the same way. Its locked crates (all MIT,
Apache-2.0, BSD, ISC, Unicode-3.0, CDLA-Permissive-2.0 or Unlicense alternatives) include
reqwest 0.13.5 and Rustls 0.23.46 with its ring 0.17.14 provider, as in the Rust backend;
their original notice texts are in `licenses/outpost/manifest.json`, the COPYRIGHT of musl
libc 1.2.5 in `licenses/outpost/musl-COPYRIGHT`.

Native project sources use async-imap 0.12.0, mail-parser 1.0.2,
icalendar 0.17.17 and rrule 0.14.0 (MIT OR Apache-2.0), with Jiff 1.0.3
(Unlicense OR MIT) for timezone resolution and jsonschema 0.63.1 (MIT) for
tool contracts. Their exact dependencies and original notices are included in
the Rust manifest. stop-token 0.7.0 omits a separate license file upstream;
its original license declaration, source archive and selected Apache-2.0
license text are supplied without changing the upstream terms.

Project output presentation files use zip 9.8.2 (MIT); the shared document core keeps zip 9.5.1 with its own lock. The backend lock also includes its typed-path (MIT OR Apache-2.0), nix and cfg_aliases (MIT) dependencies. Exact versions, original notices and their hashes are in `licenses/rust/manifest.json`.
