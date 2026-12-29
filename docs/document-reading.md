# Reading sources with Lumen

Lumen reads accessible Drive files through `lumen_files_read` and sources in a
project conversation through `lumen_project_source_read`. Files that are already
accessible do not have to be attached again. Project conversations remain limited
to the currently permitted project sources; links grant no file rights.

Supported are PDF, DOCX/DOCM, XLSX/XLSM, PPTX/PPTM, ODT/ODS/ODP,
UTF-8 text/Markdown/CSV/JSON and raster images including JPEG/PNG and the
existing HEIF/JXL conversion. Old binary DOC/XLS/PPT files need
an additional isolated converter that is not part of this reader.

PDFium reads PDF text and renders pages. If the text layer is missing or unusable,
Tesseract is used locally in the languages of the people the file belongs to (see
below). Word tables,
header/footer areas, stored Excel values and formulas as well as embedded
text in images are read. Macros and external links are not executed;
formula results are not recalculated. OCR can confuse characters.

### Languages of scans and photos

Each person has the languages their pictures are read in (Settings, Account and appearance,
"Languages in scans and photos"). The first report of the browser stores its
language and German; both can be removed. Without a report it is German. English
is always read as well. A file is read in the languages of its owner and of the
person who uploaded it; the photo text button and the PDF export use the languages
of whoever starts them.

When a person's languages change, the search index reads again: a preparation under
way starts over, and a finished one is read once more if a language joined and the
file is a picture, has recognised words, has pages without text or had nothing
to find. The old words stay
findable until the new ones take their place. First readings go first, and with
them a reading that the change cut off halfway; the next portion of a second
reading that has begun goes ahead of second readings that have not. Until a
second reading has its first portion, opening the file shows what was read before;
a file whose reading was cut off halfway is read anew as soon as it is opened.
`server/text_languages.txt` lists the language data the
images carry.

Every section contains `text`, `blocks` with method/position, `coverage` and
`next_offset`. For complete answers, keep reading until `next_offset=null`,
each time with the same revision. Long notes and earlier conversation entries
can also be read section by section. A changed or revoked
state is rejected. Earlier AI answers stay marked as such.

With `page=1` or another PDF page, `offset=0` and the same revision, the
existing tools additionally return a real MCP image block.
Raster images have page 1. The configured model must be able to accept images.
`lumen_files_read` with `path` instead of `id` shows, in the same way, a PNG or JPG from
[Lumen's computer](../deploy/code-execution.md#looking-at-pictures).
The document skill explains quality checking, evidence and error diagnosis.
No new cloud service is set up for this.

Sections that have been read are kept in a volatile RAM cache limited to 32 MiB and 128 entries.
The key binds owner, file, version and
content hash, and for the tools for files, project sources and Code material also
the reading person. Rights and version are checked again even on cache hits.
PDF continuations start at the matching page; after longer
processing, OCR returns a portion that can be continued. A restart discards the cache.
There is no new database table or permanently growing store for this.

Parsers run without network and service keys inside the existing
Landlock/seccomp boundary. At most two parsers read at the same time, for the whole
server. If somebody is waiting, a long PDF read gives up its place between two pages
and then continues reading at the same point in the same call.
Output, memory, CPU and run time are limited per call. Resource
or parser errors are not a claim that a file is damaged.
If isolation is missing, no unprotected replacement process is started.

Original files are not changed. The reader does not create a new
searchable PDF file from them and no layout-faithful translation. The browser reader
keeps its own display limits; this contract describes the AI tools.

### Image preview and image understanding

The Drive preview shows HEIC/HEIF and other raster formats through the same protected decoder as the source tool. A missing OCR text layer does not prevent viewing the image. The original stays unchanged.

Under Settings → AI and models → Image understanding, provider, access and image model can be checked and saved independently of the conversation model. The normal OpenCode provider adapter handles the image request; your own OpenAI-compatible address (`https://`, in your own network also `http://`) must be approved by the server administration, as for the conversation connection. On request, the current conversation access is explicitly taken over as a separate image access. Later changes to the conversation access do not change this image access. Empty key fields keep only the stored key of the same provider/address combination. The keys stay in the existing encrypted configuration and are not returned to the interface.

The check uses only an artificial test image. Only an invoked image tool transmits a limited JPEG page view to the chosen image provider. The conversation model stays active; local OCR needs no image provider. The result is marked as derived analysis; original source, version and rights are checked before and after the evaluation. A change or revocation of the image access during the request prevents the output. In project conversations, the same path applies only to project sources. The short-lived image session has no tools or MCP access and is deleted afterwards.

Existing saved `vision_model` selections are read only in `vision.image_config` as a separate image access and are saved in the new field at the next deliberate change of the connection. No schema or data migration, no change to personal model selections. The entry can be switched off independently. Protocol: [OpenCode Messages](https://opencode.ai/docs/server/#messages), [provider adapter](https://opencode.ai/docs/providers/).
