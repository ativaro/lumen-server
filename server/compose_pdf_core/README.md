# Lumen Compose PDF core

Source-only extraction of the existing Lumen PDF implementation. This package
contains no API route, task submission, file publication, account access or model
call. Native source/commit/hash provenance is recorded in `provenance.json`.
Native callers and the old native Compose UI are not switched by this change.
The object/parser/renderer/text-placement algorithms are reused, not replaced by
an extract-text-and-create-plaintext-PDF path.

`server.compose_pdf_process.run('inspect', source, scratch, check)` returns a
source fingerprint and typographic segments, without internal filesystem paths.
`run('write', source, scratch, check, manifest=..., translations=...)` re-inspects
the same source, verifies the complete manifest, and returns new PDF bytes and a
layout report. It does not overwrite source files or publish output. The caller
must authorize input, select dedicated app storage, limit concurrent jobs and
retain source/output identity through publication. No fallback storage is chosen.

The existing `server.sandbox.restrict(network=False)` is installed in a fresh
single-threaded child after trusted library imports and before PDF parsing.
Input is copied into a private directory outside its writable work subdirectory.
Only fixed PDF operations run; inherited descriptors are closed and the child
receives a fixed environment without service credentials. Limits: 50 MiB input,
64 MiB output, 4 MiB JSON, 90 CPU seconds, 1.5 GiB address space or any lower
inherited limit, 180 seconds wall time. Cancellation kills/reaps the process
group and removes owned temporary files. Kernel sandbox failure is an error.
The PDF child also denies process creation and process-group/namespace changes.
Its owned process group is stopped even when the leader has already exited,
before output is read. The parent opens output without following symlinks or
blocking on FIFOs, checks the regular-file size and reads/verifies one bound FD.
These process checks are not a container qualification or a dependency license
certification.

Retained native limits: at most 100 pages, 100,000 text characters and 1,500
segments. Encrypted PDFs, forms, signatures and unsupported annotations are
rejected. Image-only pages require prior OCR. Images, vectors and links are
retained. Text may shrink to 60% of the original size; overflow fails instead
of silently clipping. RTL text and unavailable complete embeddable fonts fail
explicitly. The JSON protocol preserves the exact segment and typographic-run
counts, with at most 12 segments / normally 6,000 source characters per batch;
an indivisible segment may contain up to 12,000 characters, matching the existing
native contract.

## Runtime dependencies still to integrate

The Server image currently does not supply PySide6/QtCore, QtGui, QtWidgets,
offscreen Qt platform dependencies, or a qualified static TrueType font set.
No dependencies are installed by this patch. The host check used Python 3.14
and PySide6 6.12.0 with existing system fonts. Qt supplies general font, color,
image and painting primitives; no QtPdf or PyMuPDF is used. Qt/PySide LGPL terms,
replacement/debugging rights, license/source notices, and font embedding terms
must be included/qualified before container distribution. Native third-party
notices remain applicable; no AGPL dependency is introduced by this extraction.

## Durable typed PDF jobs and UI

1. Add a PDF job/asset schema with owner, originating app/device/session,
   immutable source ID/hash, options, generation and deterministic result IDs.
   Reuse task queue/lease/cancellation and current reader fences. Do not weaken
   SQL123's text-only task contract or pretend PDF bytes are an audio/text result.
2. Add narrowly scoped Compose input/job/result routes. The same current actor
   and source proof must survive input reading, model submission and final
   publication. Dedicated app storage and reservations are mandatory; no system
   disk fallback. Retry keys bind the complete canonical request.
3. Worker calls this isolated inspection, `compose_pdf_protocol.batches/prompt`,
   the existing structured OpenCode path with `schema(batch)`, and strict
   `parse_result`; only complete results reach the isolated writer. All model
   text remains data and gets no tools, shell or file identities from the model.
4. Publish PDF and layout manifest through existing immutable/journalled object
   publication, with typed output/source relationships and read-time verification.
   Reader/Drive/handoff consumers must retain their own current permission fences.
5. Extend the existing `web/src/translate.tsx` with explicit PDF input,
   original/result pages, progress, shrink/overflow report and new-file download.
   Reuse pdfjs rendering with scoped content URLs; no broad Drive grant merely
   to make embedded Compose work. Qualify staged functional and Panorama visuals
   before the Desktop Compose switch and native caller retirement.

The separate follow-up implementation is in `server/compose_pdf_jobs.py`, SQL132,
the existing queue/worker and `web/src/compose-pdf.tsx`. It implements explicit
PDF uploads, typed immutable source/output records, strict structured model
batches without external tools, isolated layout processing, scoped history,
original/result previews, layout report and new-file download. The text-only
SQL123 contract is unchanged. Files consumers retain current typed source/output
fences and an explicit Drive copy uses the existing immutable file publisher.
There is no automatic Drive enumeration and no content migration.

Uploads use the existing process-independent upload admission and 180-second
deadline before request-body reading. PDF read snapshots have two admission
slots across API workers, read in 128 KiB chunks into an unlinked temporary file
on the configured external processing volume, and retain their slot through the
response. Streaming stops and closes resources after 180 seconds, on disconnect
or failure. No full PDF/BytesIO copy is retained for slow downloads. The explicit
`LUMEN_COMPOSE_SCRATCH` directory must already exist on a different device from
`LUMEN_DATA`, have no symlink components and retain 256 MiB free; no system-disk
fallback is selected. PDFs are limited to one simultaneous processing worker.

Source-level PG/HTTP/worker tests and an isolated real-browser run have exercised
this path with a synthetic account and PDFs; only the external model answer was
stubbed. This is not a Stage/Prod deployment or container qualification. The
shipped image still lacks the dependencies below. The actual OpenCode provider,
container sandbox, native Desktop upload/download boundary and non-Latin font
coverage remain release gates.

### Exact runtime qualification work still required

- `requirements.lock`, `requirements-hashed.txt`, `deploy/Dockerfile`: pin compatible
  PySide6 Essentials and shiboken6 (host verification used 6.12.0 on Python 3.14),
  resolve every ELF dependency of QtCore/Gui/Widgets and the offscreen platform
  and required image-format plugins against the actual pinned image. Do not add
  PySide Addons/QtPdf or copy a developer site-packages tree. Verify operation as
  UID 10001 with the existing sandbox and actual container CPU/RAM limits; the
  child currently caps address space at 1.5 GiB and CPU at 90 seconds.
- Mount/allowlist a dedicated app-data store and a separate bounded processing
  volume, configure `LUMEN_COMPOSE_SCRATCH`, and prove missing/full/read-only
  volumes fail without local fallback. Retain the existing publication marker,
  reservation, immutable object and GC qualification gates.
- Supply qualified static, embeddable TrueType families selected by
  `lumen_pdf_text.py`: Liberation Sans, DejaVu Sans, Noto Sans, Noto Sans Math.
  Test the supported script/style combinations and supply the exact selected
  font files' licenses (Liberation OFL, DejaVu/Bitstream, and the exact chosen
  Noto package's OFL/Apache notices as applicable; do not infer a license from
  the family name). Variable/CFF/embedding-restricted/incomplete fonts and RTL output
  still fail explicitly. The UI's bundled DM Sans is not the PDF font runtime.
- `THIRD_PARTY_NOTICES.md`, `licenses/`, image packaging and replacement/rebuild
  instructions: preserve the exact PySide/shiboken/Qt upstream license and
  third-party notices, LGPL/GPL base texts, corresponding-source access/offer
  where required, and compatible library replacement/debugging rights. Existing
  native guidance is at `THIRD_PARTY_NOTICES.md` and
  `native/vault-ui/LICENSES.md` in the Desktop source. Its statement that Qt is
  separately installed does not cover a future container that bundles Qt.
  Preserve existing pdfjs/font notices. No AGPL PDF engine is added by this code,
  but this source-only extraction is not license clearance for a binary image.
- Run real-provider multi-batch PDFs, original/output independent text/render
  checks, cancellation/revocation and read admission in the actual image, then
  Stage Panorama screenshots and the native Compose host boundary. Personal
  production devices and accounts are not test fixtures.

## Focused host verification

Run the isolated `unittest` module `tests/test_compose_pdf_core.py`, setting
`LUMEN_PDF_QA_ROOT` to a disposable directory on the second development disk.
Use `/usr/bin/python3 -I -B` and explicitly add only this source checkout to
`sys.path`; no ambient project/user site overrides. The synthetic independent
output check additionally uses existing `/usr/bin/pdftotext` as a test oracle,
not as a shipped runtime dependency. The suite does not require PostgreSQL,
configured model providers, user files or network services.
