# Third-party notices — Lumen Server

Photos format processing uses the separately executed system tools ImageMagick,
libjxl-tools and FFmpeg, and the dynamically loaded rawpy/LibRaw codec. See
[versions, license texts, matching sources and replacement details](licenses/photo-formats/README.md).

Lumen-owned code uses the [Lumen EULA](LICENSE). Dependencies retain their own licenses; the EULA does not replace them. Their installed license texts are supplied in `licenses/` and in the original package distributions.

Psycopg is LGPL-3.0-only and remains an independently replaceable Python package. Source: https://github.com/psycopg/psycopg/tree/3.3.6 . No restriction in the Lumen EULA applies to modifying/replacing it or debugging those modifications. Python wheels and container base images also carry their own bundled dependency notices. This inventory is not a legal certification of a future redistributed binary bundle.

Docker services: PostgreSQL 18.3 (PostgreSQL License), Caddy 2.11.2 (Apache-2.0), rest-server 0.14.0 and restic 0.18.1 (BSD-2-Clause); OpenCode 1.18.34 (MIT). Upstream components are downloaded during the local build, not relicensed as Lumen; the OpenCode security rebuild below is explicitly modified. Official sources: https://github.com/postgres/postgres, https://github.com/caddyserver/caddy, https://github.com/restic/rest-server, https://github.com/restic/restic, https://github.com/anomalyco/opencode.

whisper.cpp 1.9.4 and its GGML code use MIT; source is pinned by SHA-256 during the image build. Its miniaudio decoder offers MIT-0 or Unlicense; the unchanged license block is supplied in `licenses/whisper.cpp/miniaudio-LICENSE.txt`. The optional small-q5_1 weights derive from OpenAI Whisper (MIT), are downloaded only on administrator request and remain separate from user recordings. Source and model digests are in `server/speech_model.py`; the MIT text is in `licenses/whisper.cpp/LICENSE` and `licenses/whisper-model/LICENSE`.

## Compose PDF: dynamically linked Qt runtime

Lumen Compose uses **Qt / Qt for Python 6.12.0** under their applicable LGPLv3
terms. The Python bindings and libraries remain replaceable; they are not
relicensed by the Lumen EULA. See [license texts, source versions and replacement
instructions](licenses/compose-qt/README.md). Complete pinned Qt/PySide source
archives and the build recipe are included under `/app/licenses/qt/`. The [build selector](deploy/compose_qt_runtime.py) retains
only QtCore, QtGui, QtWidgets, their measured library dependencies, the offscreen
platform plugin and JPEG image plugin. QtPdf, QML, Designer and their tools are
not included. No AGPL PDF engine is added.

The image supplies static Liberation 2.1.5, DejaVu 2.37 and Noto Core 20201225
fonts. Their exact Debian copyright/license notices and those for required
system libraries are in `licenses/compose-qt/debian/`. Generated PDFs embed the
selected permitted TrueType fonts; the Lumen EULA does not restrict those font
licenses or rights in your own document outputs.

## Python runtime

| Package | Version | License |
|---|---|---|
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.15.1 | MIT |
| argon2-cffi | 25.1.0 | MIT |
| argon2-cffi-bindings | 26.1.0 | MIT |
| attrs | 26.1.0 | MIT |
| boto3 | 1.43.108 | See supplied notices |
| botocore | 1.43.108 | See supplied notices |
| certifi | 2026.10.19 | Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.0 | BSD-3-Clause |
| croniter | 6.2.4 | MIT |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| defusedxml | 0.7.1 | Python Software Foundation License |
| fastapi | 0.142.2 | MIT |
| h11 | 0.16.0 | MIT License |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.13.1 | BSD-3-Clause |
| httptools | 0.8.0 | MIT |
| httpx | 0.28.1 | BSD License |
| httpx2 | 2.13.1 | BSD-3-Clause |
| icalendar | 7.3.0 | BSD-2-Clause |
| imapclient | 4.1.0 | BSD-3-Clause |
| idna | 3.20 | BSD-3-Clause |
| jmespath | 1.1.0 | MIT License |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| mcp | 2.3.0 | MIT License |
| mcp-types | 2.3.0 | MIT License |
| opentelemetry-api | 1.45.1 | Apache-2.0 |
| opentelemetry-sdk | 1.45.1 | Apache-2.0 |
| opentelemetry-semantic-conventions | 0.66b1 | Apache-2.0 |
| procrastinate (queue schema vendored in `rust/src/worker/procrastinate_schema.sql`, no Python package) | 3.10.0 | MIT License |
| psycopg | 3.3.6 | LGPL-3.0-only |
| psycopg-binary | 3.3.6 | LGPL-3.0-only |
| psycopg-pool | 3.3.3 | LGPL-3.0-only |
| pycparser | 3.0 | BSD-3-Clause |
| pydantic | 2.13.5 | MIT |
| pydantic-core | 2.46.5 | MIT |
| pyjwt | 2.15.1 | MIT |
| pyotp | 2.10.0 | MIT |
| python-dateutil | 2.9.0.post0 | BSD License |
| python-dotenv | 1.2.4 | See supplied notices |
| python-multipart | 0.0.32 | Apache-2.0 |
| pyyaml | 6.0.3 | MIT License |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.9.1 | MIT |
| s3transfer | 0.19.2 | Apache Software License |
| six | 1.17.0 | MIT License |
| sse-starlette | 3.5.0 | BSD-3-Clause |
| starlette | 1.7.0 | BSD-3-Clause |
| truststore | 0.10.4 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| tzdata | 2026.5 | See supplied notices |
| urllib3 | 2.8.0 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |
| uvloop | 0.23.0 | Apache Software License |
| watchfiles | 1.3.0 | MIT License |
| websockets | 17.2 | BSD-3-Clause |
| pyside6-essentials | 6.12.0 | LGPL-3.0-only (selected runtime) |
| shiboken6 | 6.12.0 | LGPL-3.0-only |
| pillow | 13.0.0 | MIT-CMU and bundled dependency notices |
| pypdfium2 / PDFium | 5.14.0 | Apache-2.0 OR BSD-3-Clause and bundled dependency notices |

## Web runtime and fonts

| Package | Version | License |
|---|---|---|
| @floating-ui/core | 1.8.0 | MIT |
| @floating-ui/dom | 1.8.0 | MIT |
| @floating-ui/utils | 0.2.12 | MIT |
| @fontsource/dm-sans | 5.3.0 | OFL-1.1 |
| @napi-rs/canvas | 1.0.10 | MIT |
| @napi-rs/canvas-android-arm64 | 1.0.10 | MIT |
| @napi-rs/canvas-darwin-arm64 | 1.0.10 | MIT |
| @napi-rs/canvas-darwin-x64 | 1.0.10 | MIT |
| @napi-rs/canvas-linux-arm-gnueabihf | 1.0.10 | MIT |
| @napi-rs/canvas-linux-arm64-gnu | 1.0.10 | MIT |
| @napi-rs/canvas-linux-arm64-musl | 1.0.10 | MIT |
| @napi-rs/canvas-linux-riscv64-gnu | 1.0.10 | MIT |
| @napi-rs/canvas-linux-x64-gnu | 1.0.10 | MIT |
| @napi-rs/canvas-linux-x64-musl | 1.0.10 | MIT |
| @napi-rs/canvas-win32-arm64-msvc | 1.0.10 | MIT |
| @napi-rs/canvas-win32-x64-msvc | 1.0.10 | MIT |
| @tiptap/core | 3.32.0 | MIT |
| @tiptap/extension-blockquote | 3.32.0 | MIT |
| @tiptap/extension-bold | 3.32.0 | MIT |
| @tiptap/extension-bubble-menu | 3.32.0 | MIT |
| @tiptap/extension-bullet-list | 3.32.0 | MIT |
| @tiptap/extension-code | 3.32.0 | MIT |
| @tiptap/extension-code-block | 3.32.0 | MIT |
| @tiptap/extension-document | 3.32.0 | MIT |
| @tiptap/extension-dropcursor | 3.32.0 | MIT |
| @tiptap/extension-floating-menu | 3.32.0 | MIT |
| @tiptap/extension-gapcursor | 3.32.0 | MIT |
| @tiptap/extension-hard-break | 3.32.0 | MIT |
| @tiptap/extension-heading | 3.32.0 | MIT |
| @tiptap/extension-horizontal-rule | 3.32.0 | MIT |
| @tiptap/extension-italic | 3.32.0 | MIT |
| @tiptap/extension-link | 3.32.0 | MIT |
| @tiptap/extension-list | 3.32.0 | MIT |
| @tiptap/extension-list-item | 3.32.0 | MIT |
| @tiptap/extension-list-keymap | 3.32.0 | MIT |
| @tiptap/extension-ordered-list | 3.32.0 | MIT |
| @tiptap/extension-paragraph | 3.32.0 | MIT |
| @tiptap/extension-strike | 3.32.0 | MIT |
| @tiptap/extension-table | 3.32.0 | MIT |
| @tiptap/extension-task-item | 3.32.0 | MIT |
| @tiptap/extension-task-list | 3.32.0 | MIT |
| @tiptap/extension-text | 3.32.0 | MIT |
| @tiptap/extension-underline | 3.32.0 | MIT |
| @tiptap/extensions | 3.32.0 | MIT |
| @tiptap/markdown | 3.32.0 | MIT |
| @tiptap/pm | 3.32.0 | MIT |
| @tiptap/react | 3.32.0 | MIT |
| @tiptap/starter-kit | 3.32.0 | MIT |
| @types/debug | 4.1.13 | MIT |
| @types/estree | 1.0.9 | MIT |
| @types/estree-jsx | 1.0.5 | MIT |
| @types/hast | 3.0.5 | MIT |
| @types/mdast | 4.0.4 | MIT |
| @types/ms | 2.1.0 | MIT |
| @types/react | 19.3.0 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @types/unist | 3.0.3 | MIT |
| @types/use-sync-external-store | 0.0.6 | MIT |
| @ungap/structured-clone | 1.4.0 | ISC |
| bail | 2.0.2 | MIT |
| ccount | 2.0.1 | MIT |
| character-entities | 2.0.2 | MIT |
| character-entities-html4 | 2.1.0 | MIT |
| character-entities-legacy | 3.0.0 | MIT |
| character-reference-invalid | 2.0.1 | MIT |
| comma-separated-tokens | 2.0.3 | MIT |
| csstype | 3.2.3 | MIT |
| debug | 4.4.3 | MIT |
| decode-named-character-reference | 1.3.0 | MIT |
| dequal | 2.0.3 | MIT |
| devlop | 1.1.0 | MIT |
| escape-string-regexp | 5.0.0 | MIT |
| estree-util-is-identifier-name | 3.0.0 | MIT |
| extend | 3.0.2 | MIT |
| fast-equals | 5.4.5 | MIT |
| fflate | 0.8.3 | MIT |
| hash-wasm | 4.12.0 | MIT |
| hast-util-to-jsx-runtime | 2.3.6 | MIT |
| hast-util-whitespace | 3.0.0 | MIT |
| html-url-attributes | 3.0.1 | MIT |
| inline-style-parser | 0.2.7 | MIT |
| is-alphabetical | 2.0.1 | MIT |
| is-alphanumerical | 2.0.1 | MIT |
| is-decimal | 2.0.1 | MIT |
| is-hexadecimal | 2.0.1 | MIT |
| is-plain-obj | 4.1.0 | MIT |
| kdbxweb | 2.1.1 | MIT |
| kdbxweb/node_modules/@xmldom/xmldom | 0.8.15 | MIT |
| linkifyjs | 4.3.3 | MIT |
| longest-streak | 3.1.0 | MIT |
| lucide-react | 1.52.0 | ISC |
| markdown-table | 3.0.4 | MIT |
| marked | 17.0.6 | MIT |
| mdast-util-find-and-replace | 3.0.3 | MIT |
| mdast-util-from-markdown | 2.1.0 | MIT |
| mdast-util-gfm | 3.1.0 | MIT |
| mdast-util-gfm-autolink-literal | 2.0.1 | MIT |
| mdast-util-gfm-footnote | 2.1.0 | MIT |
| mdast-util-gfm-strikethrough | 2.0.1 | MIT |
| mdast-util-gfm-table | 2.0.0 | MIT |
| mdast-util-gfm-task-list-item | 2.0.0 | MIT |
| mdast-util-mdx-expression | 2.0.1 | MIT |
| mdast-util-mdx-jsx | 3.2.0 | MIT |
| mdast-util-mdxjs-esm | 2.0.1 | MIT |
| mdast-util-phrasing | 4.1.0 | MIT |
| mdast-util-to-hast | 13.2.1 | MIT |
| mdast-util-to-markdown | 2.2.0 | MIT |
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
| pdfjs-dist | 6.4.299 | Apache-2.0 |
| property-information | 7.2.0 | MIT |
| prosemirror-changeset | 2.4.4 | MIT |
| prosemirror-commands | 1.7.2 | MIT |
| prosemirror-dropcursor | 1.8.4 | MIT |
| prosemirror-gapcursor | 1.4.1 | MIT |
| prosemirror-history | 1.5.1 | MIT |
| prosemirror-inputrules | 1.5.1 | MIT |
| prosemirror-keymap | 1.2.3 | MIT |
| prosemirror-model | 1.25.12 | MIT |
| prosemirror-schema-list | 1.5.1 | MIT |
| prosemirror-state | 1.4.4 | MIT |
| prosemirror-tables | 1.8.5 | MIT |
| prosemirror-transform | 1.12.2 | MIT |
| prosemirror-view | 1.42.6 | MIT |
| qrcode-generator | 2.0.4 | MIT |
| react | 19.3.0 | MIT |
| react-dom | 19.3.0 | MIT |
| react-markdown | 10.1.0 | MIT |
| remark-gfm | 4.0.1 | MIT |
| remark-parse | 11.0.0 | MIT |
| remark-rehype | 11.1.2 | MIT |
| remark-stringify | 11.0.0 | MIT |
| rope-sequence | 1.3.4 | MIT |
| scheduler | 0.28.0 | MIT |
| space-separated-tokens | 2.0.2 | MIT |
| stringify-entities | 4.0.4 | MIT |
| style-to-js | 1.1.21 | MIT |
| style-to-object | 1.0.14 | MIT |
| trim-lines | 3.0.1 | MIT |
| trough | 2.2.0 | MIT |
| unified | 11.0.5 | MIT |
| unist-util-is | 6.0.1 | MIT |
| unist-util-position | 5.0.0 | MIT |
| unist-util-stringify-position | 4.0.0 | MIT |
| unist-util-visit | 5.1.0 | MIT |
| unist-util-visit-parents | 6.0.2 | MIT |
| use-sync-external-store | 1.7.0 | MIT |
| vfile | 6.0.3 | MIT |
| vfile-message | 4.0.3 | MIT |
| w3c-keyname | 2.2.8 | MIT |
| zwitch | 2.0.4 | MIT |

## Lumen artwork and native connector

`web/public/alpenlicht.png` is the existing Lumen Alpenlicht illustration
for Lumen Desktop. It is copied unchanged
from `desktop/wallpapers/LumenAlpenlicht/contents/images/1672x941.png` in the
Lumen repository; the Lumen EULA and any earlier applicable MIT grants remain
in force. See that repository's `desktop/CREDITS.md`.

The optional desktop pairing dialog uses the existing Lumen Desktop PySide6/Qt
runtime. Its upstream LGPL/GPL/commercial terms and replacement/debugging rights
remain unchanged. No Qt library is vendored into this server repository.

## Optional native speech synthesis

`llama.cpp b11433` is built from hash-pinned upstream source (MIT); its compiler
flags and archive digest are in `deploy/Dockerfile`, `deploy/fetch_voice.py` and
`server/voice_model.py`. Original notices for llama.cpp, nlohmann/json, cpp-httplib,
hash utilities, stb, miniaudio, subprocess and llamafile are retained under
`licenses/llama.cpp/`. No OpenMP, GPU toolkit or Qwen Python dependency is added.

The optional Qwen3-TTS-12Hz-1.7B-Base model is Apache-2.0, published by Qwen:
https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base
Original license: `licenses/qwen3-tts/LICENSE`. Lumen downloads the ggml-org GGUF
Q4_K_M backbone / Q8_0 projector conversion at immutable revision
`ca27d74bc954b73dadab5b71ca265d87fc861a7c`; exact lengths and SHA-256 digests are in
`server/voice_model.py`. These are quantized conversions of the upstream weights;
Lumen does not modify weights or bundle personal voice recordings. The model is
installed separately by the administrator, not part of the runtime image.

## Browser Vault

KdbxWeb 2.1.1 (MIT), hash-wasm 4.12.0 (MIT; Argon2 derived from Go crypto,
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

The offline `lumen-media` command adapts JPEG/PNG thumbnail and EXIF functions
from the user's Pictus project (revision `9c53210`). No Pictus web server,
database, AI models or face-recognition weights are included.

Linked dependencies: Go 1.26.5 standard library (BSD-3-Clause),
`github.com/disintegration/imaging` v1.6.2 (MIT),
`github.com/rwcarlsen/goexif` v0.0.0-20190401172101-9e8deecbddbd (BSD-2-Clause),
and `golang.org/x/image` v0.43.0 (BSD-3-Clause). Exact modules and checksums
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

- Motif taxonomy, prompt text, secondary-pet precision rule and person interaction
  design ported from Pictus `9c5321023afccfe9f37b02437e3e92ed9e7720b6`
  (`ai/pictus_ai.py`, `web/src/tabs/{Explore,Things,People}Tab.tsx`).
- dlib 20.0.1: Boost Software License 1.0. Davis King's 5-point landmark and face
  ResNet v1 weights: upstream CC0/public-domain statement, frozen at
  `fd81b6308a6a73d4ce08859eb2f4b628a21e27a2`. License/model provenance copied into
  `licenses/photos/`; the restricted 68-point weights are not included.
- OpenCLIP 3.3.0: MIT. LAION CLIP ViT-B/32 laion2B-s34B-b79K model card declares
  MIT, frozen at `1a25a446712ba5ee05982a381eed697ef9b435cf`.
  Card retained at `licenses/photos/clip-model-card.md`.
- The isolated Python environment retains dependency licenses in each installed
  distribution. CPU Torch/Torchvision and all dependencies are pinned and hashed
  in `deploy/photo-ai-requirements-hashed.txt`. No model download at runtime.

## Offline photo locality names

GeoNames cities1000 snapshot, retrieved 2026-10-09, CC BY 4.0. Lumen reduces
the upstream TSV to identifier, name, country and coordinates and distributes
the compressed result in `server/photo-data/cities1000.json.gz` (171174 places).
Source: https://download.geonames.org/export/dump/cities1000.zip. Upstream README
and full license are retained in `licenses/geonames/`. Reproduction and original
ZIP SHA256 are recorded in `deploy/build_photo_places.py`.
These names describe nearby localities, not addresses or verified boundaries.

## Local photo editing models

- U²-Net architecture and official general salient-object weights from
  https://github.com/xuebinqin/U-2-Net, source revision
  `ac7e1c817ecab7c7dff5ce6b1abba61cd213ff29`, Apache-2.0. Original general
  `u2net.pth` linked by the authors' README; no separate portrait/human dataset
  checkpoint is included. The unchanged architecture is vendored with attribution.
- Real-ESRGAN SRVGGNetCompact from
  https://github.com/xinntao/Real-ESRGAN, revision
  `a4abfb2979a7bbff3f69f58f58ae324608821e27`, BSD-3-Clause. The official v0.2.5.0
  general-x4v3 and general-wdn-x4v3 release weights are pinned by SHA256.
  The unused BasicSR registry wiring is removed from the architecture copy.
  Qualcomm's model distribution also identifies this trained model as BSD-3-Clause:
  https://huggingface.co/qualcomm/Real-ESRGAN-General-x4v3/blob/main/LICENSE.
- Source licenses are retained in `licenses/photo-edit/`; exact weight sizes,
  download sources and hashes are in `deploy/fetch_photo_edit_models.py` and
  `server/photo_edit_models.py`. No model downloading at runtime. Runtime uses
  the already pinned CPU PyTorch/Pillow environment from photo discovery.

## Local photo text recognition

Tesseract OCR (Apache-2.0) and official German/English trained data run locally.
Documentation: https://tesseract-ocr.github.io/tessdoc/. The Debian bookworm
packages are pinned in deploy/Dockerfile (engine 5.3.0-2, language data
1:4.1.0-2); package copyright and dependency notices remain in the container's
/usr/share/doc/. Leptonica and image codec libraries are supplied by Debian.
No OCR service or runtime language download is used.

- qrcode-generator 2.0.4 — MIT; local QR rendering for mobile login. License: licenses/qrcode-generator/LICENSE.

## Native Skill runtime: ripgrep

The server image includes Debian bookworm ripgrep 13.0.0-4+b2 for OpenCode Skill loading.
Its package copyright and complete license notices are installed at
`/usr/share/doc/ripgrep/copyright`; upstream: https://github.com/BurntSushi/ripgrep.
No first-run download or sandbox permission expansion is required.

## Notes visual editor

Tiptap / ProseMirror and their Markdown dependencies are bundled locally. Upstream: https://github.com/ueberdosis/tiptap and https://prosemirror.net/. Original license texts are retained under `licenses/web/`.

| Package | Version | License |
|---|---|---|
| @floating-ui/core | 1.8.0 | MIT |
| @floating-ui/dom | 1.8.0 | MIT |
| @floating-ui/utils | 0.2.12 | MIT |
| @tiptap/core | 3.32.0 | MIT |
| @tiptap/extension-blockquote | 3.32.0 | MIT |
| @tiptap/extension-bold | 3.32.0 | MIT |
| @tiptap/extension-bubble-menu | 3.32.0 | MIT |
| @tiptap/extension-bullet-list | 3.32.0 | MIT |
| @tiptap/extension-code | 3.32.0 | MIT |
| @tiptap/extension-code-block | 3.32.0 | MIT |
| @tiptap/extension-document | 3.32.0 | MIT |
| @tiptap/extension-dropcursor | 3.32.0 | MIT |
| @tiptap/extension-floating-menu | 3.32.0 | MIT |
| @tiptap/extension-gapcursor | 3.32.0 | MIT |
| @tiptap/extension-hard-break | 3.32.0 | MIT |
| @tiptap/extension-heading | 3.32.0 | MIT |
| @tiptap/extension-horizontal-rule | 3.32.0 | MIT |
| @tiptap/extension-italic | 3.32.0 | MIT |
| @tiptap/extension-link | 3.32.0 | MIT |
| @tiptap/extension-list | 3.32.0 | MIT |
| @tiptap/extension-list-item | 3.32.0 | MIT |
| @tiptap/extension-list-keymap | 3.32.0 | MIT |
| @tiptap/extension-ordered-list | 3.32.0 | MIT |
| @tiptap/extension-paragraph | 3.32.0 | MIT |
| @tiptap/extension-strike | 3.32.0 | MIT |
| @tiptap/extension-table | 3.32.0 | MIT |
| @tiptap/extension-task-item | 3.32.0 | MIT |
| @tiptap/extension-task-list | 3.32.0 | MIT |
| @tiptap/extension-text | 3.32.0 | MIT |
| @tiptap/extension-underline | 3.32.0 | MIT |
| @tiptap/extensions | 3.32.0 | MIT |
| @tiptap/markdown | 3.32.0 | MIT |
| @tiptap/pm | 3.32.0 | MIT |
| @tiptap/react | 3.32.0 | MIT |
| @tiptap/starter-kit | 3.32.0 | MIT |
| @types/use-sync-external-store | 0.0.6 | MIT |
| fast-equals | 5.4.5 | MIT |
| linkifyjs | 4.3.3 | MIT |
| marked | 17.0.6 | MIT |
| orderedmap | 2.1.1 | MIT |
| prosemirror-changeset | 2.4.4 | MIT |
| prosemirror-commands | 1.7.2 | MIT |
| prosemirror-dropcursor | 1.8.4 | MIT |
| prosemirror-gapcursor | 1.4.1 | MIT |
| prosemirror-history | 1.5.1 | MIT |
| prosemirror-inputrules | 1.5.1 | MIT |
| prosemirror-keymap | 1.2.3 | MIT |
| prosemirror-model | 1.25.12 | MIT |
| prosemirror-schema-list | 1.5.1 | MIT |
| prosemirror-state | 1.4.4 | MIT |
| prosemirror-tables | 1.8.5 | MIT |
| prosemirror-transform | 1.12.2 | MIT |
| prosemirror-view | 1.42.6 | MIT |
| rope-sequence | 1.3.4 | MIT |
| use-sync-external-store | 1.7.0 | MIT |
| w3c-keyname | 2.2.8 | MIT |

### OpenCode MCP transport security rebuild

OpenCode 1.18.34 (MIT), exact upstream commit
`aec0b9a6d8898f68f923aaf08b7306d931fd9d76`, is built from source with
`@modelcontextprotocol/sdk` 1.32.0 (MIT), addressing
[GHSA-6prh-2h8m-c8cw](https://github.com/modelcontextprotocol/typescript-sdk/security/advisories/GHSA-6prh-2h8m-c8cw).
OpenCode's existing SDK patch is retained with context rebased for 1.32.0;
its functional added and removed lines are unchanged. No custom MCP transport
or service adapter is added. `deploy/engine/` contains pinned source, Bun and
model-catalogue digests plus the complete source delta and build recipe.
The runtime image retains the upstream source archive, source patch, catalogue
snapshot, MIT notices and measured build receipt in
`/app/licenses/opencode/build/`. Only Linux x64 has been qualified;
other targets fail the recipe explicitly. Absolute build paths may change
binary bytes; pinned inputs and a measured artifact digest are recorded.

## Rust backend

The separately built Rust foundation uses Axum 0.8.9 (MIT), Tokio 1.54.1 (MIT),
SQLx 0.9.0, SHA-2 0.11.1 and UUID 1.29.0 (MIT OR Apache-2.0), and Subtle 2.6.1
(BSD-3-Clause). Serde 1.0.229 and Serde JSON 1.0.154 (MIT OR Apache-2.0)
serialize API responses. UUID v5 uses sha1_smol 1.0.1 (MIT OR Apache-2.0)
to preserve existing result identifiers; content integrity uses SHA-256.
File reading adds Object Store 0.14.1 (MIT OR Apache-2.0), Reqwest 0.13.5
(MIT OR Apache-2.0), Rustls 0.23.46 (Apache-2.0 OR ISC OR MIT), ring 0.17.14
(Apache-2.0 AND ISC), rustix 1.1.5 (Apache-2.0 OR Apache-2.0 WITH
LLVM-exception OR MIT), and Fernet 0.2.2 (MPL-2.0). The unmodified Fernet source
archive is included at `licenses/rust/sources/fernet-0.2.2.crate`; its license
applies to those files. Base64, percent-encoding, tempfile and tokio-stream
retain their original notices and exact resolved versions in the manifest.
Exact resolved versions, declared expressions and original notice texts
are supplied in `licenses/rust/manifest.json` and the referenced files. Rust
standard-library notices are copied from the pinned Rust 1.99.1 build image.
The Lumen EULA does not replace any of these third-party licenses.

Notes cache revocation enables SQLx's minimal `sqlite-bundled` feature, using
the already pinned libsqlite3-sys 0.37.0 and SQLite 3.51.3. SQLite's source is in
the public domain (the original notice is in the bundled sqlite3.h/sqlite3.c);
the Rust binding retains its MIT license. Dynamic extension-loading features
are not enabled. Existing cache databases and their journaling remain in place.

Native Notes tag processing uses Saphyr Parser 0.3.3 (MIT OR Apache-2.0),
Caseless 0.2.2 (MIT), and Unicode Normalization 0.1.24 (MIT OR Apache-2.0).
Unicode 16 matches the existing Notes identity contract; the generated word/digit/printability
ranges are derived from that version, not the compiler's newer Unicode tables.
Original package notices and the Unicode License V3 are included in the Rust
manifest. The Unicode license also applies to those generated property ranges.

Notes capture uses Speedate 0.17.0 (MIT), the same parser version used by the
installed Pydantic Core 2.46.5 input boundary. Its original license and the notices
for lexical number parsing and Strum are included in the Rust manifest.

Opaque photo-key envelopes use RustCrypto PKCS#1 0.8.0, SPKI 0.8.1 and DER 0.8.3
(MIT OR Apache-2.0) to parse public-key formats. Original notices and exact
lockfile versions are included in `licenses/rust/manifest.json`.

Local photo-place data is decompressed by flate2 1.1.10 (MIT OR Apache-2.0),
miniz_oxide 0.9.1 (MIT OR Zlib OR Apache-2.0), crc32fast 1.5.4, adler2 2.0.1
and simd-adler32 0.3.10. Exact original notices are in `licenses/rust/manifest.json`.

The native memory encoder uses ort 2.0.0-rc.15 (MIT OR Apache-2.0, `load-dynamic`:
no ONNX Runtime binary is downloaded or linked at build time) and tokenizers 0.23.2
(Apache-2.0, with fancy-regex instead of the Oniguruma C library). Their resolved
dependencies carry only MIT, Apache-2.0, ISC or Zlib terms; exact versions and
original notices are included in the Rust manifest.

The native Code project runtime reads and writes project archives with tar 0.4.46
(MIT OR Apache-2.0) and filetime 0.2.29 (MIT OR Apache-2.0); their original
notices are included in `licenses/rust/manifest.json`.

Native project sources use async-imap 0.12.0, mail-parser 1.0.1,
icalendar 0.17.17 and rrule 0.14.0 (MIT OR Apache-2.0), with Jiff 0.2.39
(Unlicense OR MIT) for timezone resolution and jsonschema 0.60.2 (MIT) for
tool contracts. Their exact dependencies and original notices are included in
the Rust manifest. stop-token 0.7.0 omits a separate license file upstream;
its original license declaration, source archive and selected Apache-2.0
license text are supplied without changing the upstream terms.
