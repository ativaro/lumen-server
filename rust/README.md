# Rust backend — Drive reads, writes and sync

Staging and Production route 49 explicit method/path contracts to Rust. The full list and installed hashes are in `../../release/rust-drive/qualification.json` and each environment’s `prepared.json` / `installed.json`. Nine authenticated Drive tools use the native executable packaged in the API and worker. Staging exercised upload, retry, independent copy and document decoding through HTTPS, then read the same stored bytes on rollback and reinstall. No application jobs have moved to the Rust queue worker. No database rewind or schema change.

R06 evidence: `../../test/functional-acceptance/rust-r06-qualified.json` and
`../../release/rust-pilot-indexed/`. Local API latency gains include indexed SQL
changes; they are not a Rust-only or whole-server speedup. The ten-account HTTPS
Staging target, external review and human acceptance remain explicit R25 items.

Original R06 GET routes: `/api/me`, `/api/drive/browse`, `/api/drive/inventory`,
`/api/files`, `/api/file-folders`, `/api/file-destinations`, `/api/files-storage`,
`/bridge/drive/inventory`, `/bridge/drive/search`, and `/api/files/{identity}`
with `/access`, `/activity`, `/versions` and `/content`, plus
`/bridge/drive/files/{identity}/content`. Do not
route `/api/*` or the entire Drive area to this candidate.

```
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --locked --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path rust/Cargo.toml
# rust/tests/lifecycle.rs starts the API only with LUMEN_TEST_DATABASE_URL (an empty test database)
# api needs the existing isolated test DB URL and origin in its environment
cargo run --locked --manifest-path rust/Cargo.toml -- api
```

`LUMEN_RUST_LISTEN` defaults to `127.0.0.1:8090`. The container listens internally
on port 8090 and runs as UID/GID 10001. Tests and development must publish it only
on loopback. API requires `LUMEN_DATABASE_URL` and `LUMEN_ORIGIN`; `/readyz` checks
the real database with a one-second bound. Worker mode still reports only process
readiness and needs no credentials. No model/provider is contacted. SIGINT and
SIGTERM stop accepting work and allow at most ten seconds to drain; a forced
expiry exits nonzero. Download tasks live only for their response; no queue jobs
have moved. The R08 document decoder uses a bounded child process.

Axum 0.8.9 and Tokio 1.54.1 are exact dependencies; Cargo.lock binds transitives.
The Docker build pins Rust 1.100.0 and Debian by image digest. It starts from a
clean base and does not inherit the Python API image. Rust dependency notice
texts and their lock hash are in `../licenses/rust/manifest.json`; the build adds
standard-library notices from the pinned compiler. The R04 library now uses SQLx
0.9.1 (PostgreSQL/Tokio/rustls only), SHA-256, constant-time CSRF comparison and
UUIDs. Optional MySQL/SQLite/macros appear in Cargo's lock/metadata inventory but
are not compiled. Object Store and Reqwest now implement S3 reads, using the same
ring provider as SQLx. No AWS-LC/OpenSSL implementation is added alongside it.

## Request timing

Each request reports its header-ready time (`app`) and database pool acquisition
(`db_pool`) in `Server-Timing` and its bounded request log. Acquisition includes
connection setup/checks and queueing, but excludes `BEGIN` and later SQL work.
Concurrent requests have separate task-local counters. Download-body work after
headers is outside this measurement; total SQL execution time is not reported.

## Request boundary

`access::Database` owns a private pool (at most eight connections, two seconds
to acquire). `begin` validates the existing `lumen_session` cookie against the
Python-issued session rows, rejects unsafe requests without the configured
Origin and CSRF, and verifies live device/account/app/origin/revision bindings.
Device sessions never inherit administration rights. No passwords, refresh,
pairing, login or second-factor flow has moved; no schema/data migration exists.

Privileged operations are fixed identity queries, the actor-bound backup-size
aggregate, a visible Code result's project membership lock, and name resolution
for RLS-visible file members/share recipients, the storage locator of an
actor-visible file, and the two existing global PDF reader slots. None accepts arbitrary SQL or a
caller-selected actor. They restore `lumen_app` before returning; failures roll
back the request. Backup paths, device keys and a global user directory are never
returned.
Session, user,
device and desktop-proof rows stay locked until the request commits or drops;
revocation serializes with that transaction. Expiry is checked again after lock
waits. Only then does the connection switch to `SET LOCAL ROLE lumen_app` and a
transaction-local `lumen.user_id`. The role must be non-owner, non-login, neither
superuser nor RLS-bypass. A dropped transaction rolls back. Pool return resets
role/settings and rejects connections that retain an actor. Statements are
bounded to five seconds, lock waits to two, idle transactions to fifteen.
Close/drop the transaction before unrelated provider/network work.
The PDF slot is the sole exception: it holds only a global advisory lock, never
actor rows; its idle timeout is disabled until the bounded response drops it.

`Scope::Profile` is exclusively the identity/logout boundary. `Scope::Area`
checks primary app grants; neither replaces a route's method/object-specific
policy or delegated cross-app proof. `Scope::File` additionally restricts desktop
apps to a confirmed Inbox copy with its live Drive grant. The object reader
checks the Mobile file area and current file/task associations, retains existing
Compose/PDF/Audio/Inbox/Code result policies and validates bound Markdown IDs,
versions, length and SHA-256. Those policies move with each route (R05
onward); the access module is not a complete port of desktop/mobile
allowlists. Do not expose generic SQL or the private pool to handlers. Original
query errors and credentials are not returned or logged by this layer.

## File bytes

`file_content` and `file_storage` read the existing plaintext and authenticated
LUMOBJ01/AES-256-GCM objects, including the existing Fernet-encrypted storage
configuration. They do not migrate or rewrite data. The process needs the same
`LUMEN_SECRET_KEY`, `LUMEN_DATA` and `LUMEN_STORAGE_ROOTS` for mounted folders.
S3 addresses come from the encrypted target configuration. Bound PDFs also require `LUMEN_COMPOSE_SCRATCH` on a
separate volume with at least 256 MiB free. There is no local storage fallback.

Filesystem opens use directory descriptors, regular-file checks and NOFOLLOW;
S3 uses explicit credentials/region, path-style keys, a shared HTTP pool,
five-second connect/30-second request timeouts, at most two retries and no
redirects. S3 ranged reads are pinned to the HEAD ETag, check returned ranges and
lengths, and retain at most one 4 MiB cache. Decryption retains one 64 KiB record;
response chunks are at most 128 KiB with a one-item channel. Catalogue headers,
lengths, record tags and object identity are authenticated before release.

Single Range/If-Range, ETag, 416 and safe inline MIME contracts match Python.
Bound results are checked against their saved hash before headers; PDF snapshots
use the same two PostgreSQL reader slots as Python and an unlinked external spool.
Preparation is bounded to 120 seconds, a PDF response to 180 seconds. Client
disconnect drops the source, spool, and reader slot. Synchronous filesystem
syscalls still depend on the host's mount timeout; no real NAS outage was claimed.

Fresh authority and exact file/task bindings are checked after storage I/O and
before every chunk. This also covers ordinary owner/device reads, extending
revocation protection beyond Python's shared/bound-file-only validation. Bytes
already validated and queued in bounded transport buffers cannot be recalled.
No database actor transaction remains open while waiting for network/storage.

`tests/test_rust_content.py` compares real Rust HTTP bytes/headers against Python
on synthetic browser/native/mobile/Inbox sessions. Python produces the objects;
the same tests cover local/filesystem storage and a local Moto S3 service. The
six S3 transport cases also run against the existing isolated MinIO test image
to verify actual signed requests, with per-test buckets removed afterwards.
No production bucket is used. A controlled HTTP server checks ETag conditions, malformed
ranges/bodies, redirect denial, and revocation during an in-flight storage read.
Long response tests cover user/session/device/share revocation, disconnects and
PDF slot/spool cleanup. Real client/staging/performance acceptance remains separate.

`tests/test_rust_access.py` uses the existing disposable-DB runner and real
Python-issued browser/desktop/mobile sessions. It passes a mode-0600 fixture to
the ignored Rust PostgreSQL contract and deletes it afterwards. The explicit
runner is required; a normal `cargo test` alone is **not** a database pass.
It covers A/B/project RLS, 24 concurrent requests, denied writes, CSRF/Origin,
revoked/expired/misbound sessions, device restrictions, row-lock races,
statement/pool timeouts, SQL errors, task cancellation and panic. A one-slot pool
proves cleanup on the *same PostgreSQL backend PID*, not just a fresh socket.

The pinned SQLx source was checked at `sqlx-core/src/transaction.rs` (`Drop` queues
rollback) and `sqlx-core/src/pool/connection.rs` (release callback/error disposal).
Real PostgreSQL tests verify these properties rather than assuming them.

`begin_device` accepts the existing paired-device bearer token exclusively on
bridge routes. It holds user/device revocation fences, checks the requested
capability and records `last_seen`. Cookies cannot substitute for that credential,
and bearer tokens cannot substitute for web sessions. Inventory cursor v3 retains
the exact existing ASCII JSON hash so Python's delta route can consume it.

`tests/test_rust_api.py` compares real Rust HTTP responses with the Python API on
the same isolated fixtures: A/B sharing and revocation, paging, full-text snippets,
literal search characters, destination ownership, aggregate backup isolation,
mobile Photos restrictions and denied desktop app access. API SIGINT/SIGTERM and
safe request logs are checked too. Logs contain only route patterns, random
request IDs, method, status and duration; no query values or credentials.
The separate local browser receipt binds actual web assets and explicit test
route ownership. It is not native device, staging or performance acceptance.

Design references checked 2026-11-06:
- [Axum 0.8.9](https://docs.rs/axum/0.8.9/axum/)
- [Tokio shutdown](https://tokio.rs/tokio/topics/shutdown)
- [Cargo locked builds](https://doc.rust-lang.org/cargo/commands/cargo-fetch.html)
- [RustSec advisory checking](https://rustsec.org/)

R03 release integration and rollback qualification remain recorded in
`../tasks/todo.md`. Passing a process test does not authorize replacing the
current Python API with this candidate. The R03 image is an older foundation;
API image qualification must supply the database and origin for this new source.

`tests/test_rust_files.py` compares all four object-read responses with Python
over real HTTP, including project/shared-file isolation, inherited roles,
Mobile areas, Inbox attachments, Compose/PDF/Audio/Inbox/Code artifacts, changed
source permissions/revisions and share revocation during a PostgreSQL lock wait.
UUID v5 uses SHA-1 only to preserve existing result IDs; byte integrity remains
SHA-256. Content-route and storage-stream coverage is recorded separately above.

## R07 — pinned queue contract

`queue.rs` calls the existing Procrastinate **3.10.0** PostgreSQL functions:
`fetch_job_v2`, `register_worker_v1`, `update_heartbeat_v1`,
`finish_job_v1`, `retry_job_v2`, and `unregister_worker_v1` (all with the
`procrastinate_` prefix). No schema change or replacement broker is introduced.
The upstream [architecture](https://procrastinate.readthedocs.io/en/stable/discussions.html)
puts these operations in SQL specifically to permit compatible non-Python consumers.
The installed pinned package's `sql/schema.sql` is the version-specific authority.

- A consumer has one assigned queue/task pair. An unexpected task rolls back the
  claim and returns an error. It must stop for operator correction, not spin.
- Claims use upstream priority/schedule/lock/SKIP LOCKED semantics. Each checkpoint
  locks the registered worker and compares job ID, worker ID, attempt, task, queue
  and `doing` state. Old claims cannot acknowledge a redelivered job.
- The caller sends heartbeats on a bounded interval (existing Python workers use
  10 seconds, stale threshold 30 seconds). Worker deletion fences old processes.
- Domain progress, generation-guarded publication and queue acknowledgement can
  share the same short transaction. Cancellation refuses success and rolls back
  pending domain writes. Never hold this transaction across external work.
- Retry is an explicit handler decision, never automatic transport recovery.
  Unknown external outcomes remain interrupted for inspection. Existing Python
  recovery currently owns expired domain leases; native recovery ownership and
  production handler activation remain the later per-domain/R23 work.
- The core is qualified, **not yet wired to production jobs**. The only Rust handler
  is a test-only synthetic task with no source/provider/file access. Domain grants,
  source revocation, process supervision and handlers must be qualified when each
  real domain moves; a queue claim is not authorization.

`test_rust_queue.py` runs the real compiled Rust test executable against a disposable
PostgreSQL database created by the existing runner. Ten tests cover concurrent
claim, Python/Rust mutual ownership, generation, cancellation, explicit retry,
heartbeat/pruning, foreign queues, duplicate delivery, and SIGKILL before claim,
after claim/start/progress, before publication commit, and after commit. Existing
Python enqueue/recovery/process contracts also pass. These are direct checks, not
elapsed-time stability or independent human review. No test hook ships in the binary.

## R08 storage and uploads (source qualified, not deployed)

Nine Drive agent tools share the native API domain functions. The fixed local
`lumen-backend tool` entry reads bounded JSON from stdin and returns bounded JSON;
it never listens on a network socket. A task call contains only its saved task ID,
receipt ID and generation. Identity, destination, tool, parameters and automation
origin come from that receipt/task, under RLS and live lease/device checks. The
Python dispatcher still owns unported origin/policy checks and retains their
fences. Both API and worker use the packaged `/usr/local/bin/lumen-backend`
(`LUMEN_RUST_TOOL_BINARY` overrides its absolute path in local tests). These
nine registrations keep their schemas and descriptions only. A native failure
never retries the write in Python.

The existing read-only MCP catalogue has no queued task. Its separate local
reader envelope uses the authenticated caller's saved device and a fixed read
allowlist. It resolves the account from that device and never creates fake tasks,
sessions or receipts. Neither envelope is a public authentication protocol: the
trusted local caller's database credentials authorize the process boundary, not
knowledge of a task, receipt or device UUID. Write tools cannot enter reader mode.
Browser, Mobile and native reader behavior and result-artifact provenance remain
distinct; the internal worker identity cannot be produced by the HTTP extractor.

`tests/test_rust_tools.py` exercises all nine tools, a real worker, all six MCP
reads, audience restrictions, Mobile expiry, original-byte copy/readback, exact
retry, stale revisions, uncertain failures without fallback, and automation
origin propagation. The combined tool/file/copy/edit/API run passed 85 cases.
Local process overhead is bounded in the tests but is not a production speedup
measurement. No provider or personal account was used.

`POST /api/files` has a native Browser/Mobile implementation;
`POST /bridge/drive/upload` uses the same publisher with a paired-device identity
and its required request ID, digest and replacement revision. It streams the
multipart body into a private temporary file, preserves upload IDs/fingerprints,
versions, quota and Photo MIME normalization, and publishes through the existing
owner lock and committed `storage_gc` marker. The existing Python reader and sync
API can consume the bytes. Two uploads per API process leave pool capacity for
reads; fields are bounded, idle body reads time out after 60 seconds, and the
owned publication task after 240 seconds. The ten-second shutdown budget includes
owned publishers after an HTTP disconnect. Body parsing does not hold a DB slot.

The storage writer uses the existing `LUMOBJ01`/HKDF/AES-GCM format and create-only
local/filesystem/S3 writes. It verifies decoded bytes before publishing metadata.
S3 uses the installed Object Store SDK, with a small signed conditional completion
request because its public multipart completion defaults to overwrite. HTTP 200
with an S3 error body is a failure; uncertain replies are resolved by readback.
Part buffers are capped at 32 MiB (files above roughly 312 GiB are rejected).
The per-account file quota is optional and defaults to unlimited.
A process kill may leave an unfinished remote
multipart upload; no complete file metadata is claimed for it. Bucket lifecycle
cleanup of abandoned multipart parts is not provided by this slice.

Checks include Python crypto vectors, all three storage types, encryption on/off,
exact retries, quota/lock/path failures, native HTTP versions and shares, all
Photo input formats, Mobile revocation, slow/disconnected requests, actual SIGKILL
and restart before publication, with and without collecting the orphan first.
Evidence: `../../test/functional-acceptance/rust-r08-upload-qualified.json`.
RustSec reports no known vulnerabilities or warnings for the recorded snapshot;
original notices for Axum's newly enabled multipart dependencies are included.

`DELETE /api/drive/uploads/{identity}` and its bridge equivalent cancel only the
current principal's saved transfer, including old transfers. Unlink and directory
fsync retain the transfer lock; a failed metadata commit can be retried. Published
files survive cancellation, and directory symlinks are rejected.

The native `/api/drive/uploads/{identity}` and bridge contracts now also support
begin/status/chunks/finish. Bytes are fsynced before acknowledging the offset;
retries truncate uncommitted suffixes. Publication uses the same writer as direct
uploads, without a second whole-file copy. Completion and the saved file commit
together; uncertain Python finishes are recovered using the original receipt.
Browser/Mobile user principals and native/Code device principals stay distinct.
Code requires its existing Code/Tasks/Drive/Artifacts grants. Project membership
and exact device/session/receipt authority stay locked during publication.

Existing approved historical receipts remain readable: original IDs, JSON hashes,
metadata, lineage and Mobile approval snapshots are checked; no old destination
selector is accepted for a new request. Historical completed Mobile files are
also byte verified. Revoked/orphan stage cleanup retains per-transfer locks;
active stages are excluded in one query rather than checked in separate DB
transactions on each begin. A blocked fsync retains the lock until completion or
process exit; no hung-NFS or power-loss durability claim is made.

The final upload suite has 49 passing cases, plus two project-revocation cases
with real S3 publication barriers. Actual process kills retain resumable bytes
and preserve exactly one publication, with/without orphan storage collection.

Native Mobile `review`/`adopt` also matches the existing Python preview and receipt
format. Eleven additional cases cover both runtimes, current/historical stages,
original metadata, expiry/grant changes and conflicting receipts. Review writes
no receipt; adoption requires the exact fresh fingerprint and changes no file
metadata. Owned requests now share pool-timing propagation with direct uploads.

File-family rename/move/trash/restore and favorites, plus folder creation/editing,
are native. Eleven HTTP cases cover Python readback, bounded trees, shared private
ancestors, concurrent revisions, transaction rollback and revocation during lock
wait. Browser, Mobile and paired clients retain their distinct access contracts.

Native share views and writes retain owner-only management, individual/inherited
visibility, Mobile consent and revision/share-ID checks. Six HTTP cases include
Python retry/readback, waiting for an active consumer before revocation and atomic
rollback when event publication fails.

The native sync journal preserves v3 cursors and 200-event pages, including old
ID-only events resolved in one batch. Three HTTP cases cover Python parity,
pagination across a real process restart, grant changes and actor isolation.

Native copies and restored versions retain exact source bytes and Python receipts.
Fourteen HTTP cases cover all three stores, read-only shares, independent copies,
version history, quotas, processing/storage limits and conflicting reservations.

Native app-result saves release source-reader locks during I/O, then recheck
source and session before atomic publication. Sixteen cases cover exact copies,
unchanged user edits on retries, PDF and unbound large files, quotas and Mobile
grants. Actual S3 barriers prove logout, expiry and source changes prevent saving.
Bound text stays in a bounded anonymous memory file; PDFs use the existing
processing slots and external scratch. All thirty derived-file tests pass.

Historical native binding APIs retain explicit preview/confirmation, cancellation,
resume and original receipts. Twenty HTTP cases include fifteen existing Python
contracts routed through Rust, actual lock waits and full Unicode name conflicts.
Name folding uses the existing PostgreSQL 18 `casefold` with `pg_unicode_fast`
([documented behavior](https://www.postgresql.org/docs/18/functions-string.html));
Stage/Prod already run the pinned PostgreSQL 18.3 image. No new dependency/schema.

R08 remains open for installed writable-mount qualification, rollback and scoped cutover. The previous subtask list omitted these inventoried entries.
The live R06 image and GET-only routing remain unchanged. No schema/data migration
or broad `/api/files` routing is authorized by this local qualification alone.

The grouped file regression run passes 237 cases. Mobile confirmation routes now
register only under `/api/drive/uploads`: the accidental Bridge aliases could
never authenticate a Mobile actor and are removed. Fifteen targeted confirmation
and inventory cases pass; these changes are not installed yet.

The native `/bridge/drive/documents/read` transport now streams explicit originals
(up to 512 MiB) to the existing dedicated scratch volume, admits two decoder
requests, and rechecks paired-device authority before and after extraction. The
reader is `lumen-document`, the document core shared with the desktop (unchanged
copy of a pinned Desktop revision in `shared/document-core`, updated and checked by
`../scripts/update_shared_crates.py`; its own `Cargo.lock`, notices in
`../licenses/document-core`). The memory search's sentence encoder is shared the same way
(`shared/sentence-encoder`, a library of this crate bound by `Cargo.lock`; `src/memory_encoder.rs`
only names the bundle's files and checks them), and so is the control of OpenCode
(`shared/engine`: the loopback client, process reaping, the reply loop of one prompt, SSE/JSON frame
checks and the compaction plugin; profiles, sandbox and session policy stay in
`src/engine_process.rs`, `src/engine_session.rs` and `src/engine_response.rs`), and so is the
persona (`shared/persona`: catalogue, profile resolution, conversation preset and style text; storage,
access and routes stay in `src/persona.rs`), and so is the memory search (`shared/memory`: the Unicode 16
terms and folding Notes also use, the ranking of memories and notes and the forgetting fingerprint;
authorization, meaning scores and excerpts stay in `src/memory_retrieval.rs`). It runs behind `lumen-backend isolate` without
network or credentials and reports located text blocks as JSON lines; offset,
budget and bookmark stay in `src/document_read.rs`. `LUMEN_DOCUMENT_BIN` names the
program (default `/usr/local/bin/lumen-document`). No Python takes part in reading.
The PDF workshop (`src/pdf_codec.rs`: inspect, write a translated copy, export with
rotation, redaction and recognition) uses the same program with `pdf-translate` and
`pdf-export`; the Python/Qt workshop and PySide6 are removed.
The packaged image carries the reader,
Tesseract (the languages in `server/text_languages.txt`) and HEIC/JXL libraries. Fifteen real formats plus
parallel OCR, protected/corrupt PDFs and device revocation passed over HTTP
with a read-only root and a 512 MiB limit.

Sixteen HTTP/process cases pass: all nine modern Office formats, PDF, text and
real PNG OCR, Unicode portions, protected/broken files, device revocation during
decoding, the two-request bound, parent SIGKILL and a streamed 514-MiB rejection.
The parent-death check observes child exit before test cleanup. After SIGKILL, the next request reclaims only native reader directories with
the exact marker and an unlocked directory lease. Active directories, foreign
markers and FIFOs are retained; the recovery test checks all three boundaries. The
existing Python document sandbox remains responsible for codec isolation and
CPU/memory limits. [Tokio child lifecycle](https://docs.rs/tokio/1.54.1/tokio/process/struct.Command.html)
uses `kill_on_drop`; no secret environment or shell is passed to the decoder.

The immutable candidate `a624d93a878bc36257c26541caaa18d711fafe88b3b17f6250d756dae616ddd5`
(source `277a0d7`) passed the existing `write` image profile: read-only rootfs,
512-MiB cgroup, upload/edit, actual SIGKILL resume and exact retry, followed by
readback with the unchanged previous Python image (no source overlay) and a
second native start. This is a two-actor loopback contract test, not the final
HTTPS load or installed mount qualification. The candidate remains uninstalled.

### Photo codec supervision

The worker starts the installed `lumen-backend photo-codec` for each photo job.
The original and any editing recipe are prepared in a private job directory.
Rust orders the offline steps, limits each stage, checks the render report
before delivery, and ties child lifetime to the worker. No database or
provider credentials are inherited by decoders. The worker continues to verify
access and the task generation, and publishes the results in its existing
fenced transaction.

The working raster is native: `lumen-backend photo-raster DIR MIME MODE`
(`src/photo_raster.rs`) runs behind `isolate` in the job directory. It decodes
JPEG, PNG, GIF, BMP, TIFF, WebP (`image`) and JPEG XL (jxl-oxide), converts
embedded ICC profiles to sRGB (moxcms), applies the EXIF orientation and bounds
the raster to 8 megapixels. HEIC/HEIF and the WebP delivery go through
ImageMagick's `convert`, AVIF through libavif's `avifdec` (alpha and profile
kept; its `irot`/`imir` turn is applied here), camera RAW through LibRaw's
`dcraw_emu` and `raw-identify`, each as a child behind its own `isolate` request. Video posters
and playback files come from ffprobe/ffmpeg, started by `photo_codec.rs` the
same way.

The photo analysis is the separate program `lumen-photo-ai` (`rust/photo-ai`, its
own `Cargo.lock`): `lumen-photo-ai analysis DIR MODELS` reads the raster
`analysis-source.png`, scales it as Pillow's `thumbnail((1600, 1600))` did, finds
faces with dlib 20.0.1 (frontal detector on the picture enlarged once, 5-point
landmarks, the 128 numbers of the face ResNet; the same numbers as dlib's Python
binding gave) and scores the picture's SigLIP 2 B/16-224 image features against the
text features of the ten fixed prompts (`src/categories.json`). The image encoder
runs on ONNX Runtime, whose library `LUMEN_ONNX_RUNTIME` names
(`/opt/onnxruntime/libonnxruntime.so.1.30.0` in the image), with two threads; the
program insists on `ORT_DISABLE_TELEMETRY=1`, without which that library writes a
device identifier and an upload queue below `HOME`.
`photo_codec.rs` starts it behind `isolate`: offline, job folder writable, models
and library read-only, 6 GiB address space, 150 processor seconds. dlib's two
model files are pinned by checksum in the program. `siglip2-vision.onnx` is the pinned upstream image encoder.
The fixed prompt vectors are in `deploy/photo-models/siglip2.json`.
To regenerate them when updating the model, run
`python deploy/fetch_photo_models.py MODELS`, then
`lumen-photo-ai prepare MODELS > MODELS/siglip2.json` with the pinned ONNX Runtime
and telemetry setting above. Compare the references with `lumen-photo-ai check`
and update the fixed file and checksum pins together. Classification uses the image encoder and the ten frozen vectors. Bilinear resize to 224 by 224 and normalization to
[-1, 1] follow the model's processor. The top category needs a cosine score of at
least 0.058. The second and third each need at least 0.08.
`lumen-photo-ai check MODELS` checks ten reference scores from an
independent inference run. Existing categories and user corrections keep their
keys and remain searchable without reanalysis. dlib is C++: the crate's only unsafe code is the one call
into the shim `src/dlib.cpp`. Building the crate needs a C++ compiler and
`LUMEN_DLIB_SOURCE`, the folder of the unpacked `dlib-20.0.1.tar.gz`
(`licenses/photos/dlib-provenance.json`); nothing is downloaded during the build.

Analysis returns the normalized 768-component image vector with its categories.
In `stream` mode, a line of the form `RECEIPT vector` requests only that vector.
The worker accepts `warm` and `embed` at `photo-search/query.sock`. It starts
one isolated `lumen-photo-ai text DIR MODELS` on demand and closes it after ten
idle minutes. The child prints `ready`, then accepts one receipt and JSON string
per line. It lowercases Unicode and retains 64 tokens including the end marker.

When building from source, the build fetches the full 1,129,469,657-byte text
model and its 34,363,039-byte tokenizer. `lumen-photo-ai shrink SOURCE MODELS`
writes the pinned compact encoder, word table and tokenizer to a separate
`/opt/photo-search-models` directory. `check` compares a German sentence against
the full encoder. Published builds use the verified `photo-models` build context.

`lumen-photo-ai edit DIR MODELS` runs the editing models on the raster
`edit-source.png` (8-bit RGB or RGBA, nothing else is accepted) for the recipe in
`recipe.json`: cutout with BiRefNet_lite at 1024 x 1024 (`mask.png`, and the mask
times the picture's alpha as the alpha of `variant.png`), upscale and restore with Real-ESRGAN's
compact network over tiles of 128 pixels with a 36-pixel halo. `realesr.onnx`
holds the parameters of both checkpoints and blends them in the graph from two
scalar inputs, the strength and its complement, as the retired Python step
blended the weights. `photo_codec.rs` starts it like the analysis, with 64 MiB
file size and 900 processor seconds; its JSON line (`model.json`) names the
models (upstream files and checkpoints) with their checksums, which the worker checks and stores
with the recipe. `birefnet-lite.onnx` is the authors' ONNX file with each deformable
convolution rewritten to the operator `DeformConv` (same weights; about 2 GiB of
memory for a cutout instead of more than 6 GiB), `realesr.onnx` is Real-ESRGAN's network,
and `edit.json` holds the checksums of the sources and of both files and PyTorch's
values for a fixed input; all three come from `deploy/convert_photo_edit.py` at image
build time, and `lumen-photo-ai check MODELS` covers all of them (the image build runs it
inside the 6 GiB address space of an editing job). No Python program of the server runs
in the image any more.

For host-side photo tests build with `cargo build --locked --manifest-path rust/Cargo.toml`
and set `LUMEN_RUST_TOOL_BINARY` to the absolute path of the resulting executable.
