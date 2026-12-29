# Text from photos into Lumen Notes

As of 2026-10-09. Local Tesseract text recognition, in the languages of the person who starts it, is
connected as a controllable task of its own. In the photo details, the result can be
checked and corrected. Only “Save as a new note in Lumen Notes” creates
a new note in the chosen collection. Source, fixed file version and
recognition time are in the text; the normal note interface shows the time of change.
The individual approval for AI is explicitly off, independent of the collection rule.

The original is not changed. JPEG/PNG are oriented locally, normalized to at most
8 megapixels and composited onto white. Tesseract runs without network in a
limited child process: two threads, 1 GiB of virtual memory, 120 CPU seconds and
150 seconds of run time. At most 1 MiB of output or 160,000 characters.
Handwriting and poor photos can produce recognition errors; the preview stays
editable. No automatic creation or passing on to AI.

Before processing, publication and note takeover, resource rights,
source version and file access are checked. The same takeover attempt creates no
second note. A replaced or removed source is rejected.

Engine: Tesseract 5.3.0-2 with Debian language packages 1:4.1.0-2 in the container,
Apache-2.0, package license texts under `/usr/share/doc`. See THIRD_PARTY_NOTICES.md.
No downloads at run time. OCR models and the image editing models are independent.

## Evidence

- 24 backend tests: real text recognition, manual correction, time/source, AI block,
  idempotency, another account, revocation before publication, import/tasks.
- Container without network, 1 GiB/2 CPUs/read-only: a German and an English
  synthetic document recognized in 0.26 seconds.
- Go output including EXIF-oriented OCR file and unchanged source.
- Web build; browser: existing artificial project note photo recognized, error
  corrected, explicitly saved and opened in Knowledge; “Individually locked”
  and time stamp visible. Screenshot `lumen-ocr-wissen-test.jpg` in the demo directory.

In addition, preview publication now updates file key, size and SHA atomically when the
renderer bytes change. Old keys stay readable until the commit;
storage quotas only count the increase. This way, older
previews match their stored checksums after renewed processing.

## Historical installation evidence of 2026-10-09

Combined state acf6470 with web reader up to 921164c, API/worker
`lumen-server-photos-ocr:acf6470`, web `lumen-server-web-photos-ocr:acf6470`.
102 Python files in the image identical by hash, API healthy. In addition 29 reader tests
passed. An HTTPS browser started OCR on the existing artificial
project note photo; the real worker delivered the text. No additional note was created in the
private account. Screenshot `lumen-ocr-live.jpg`.
No push. Independent review after retry fix: APPROVE.
