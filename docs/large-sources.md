# Large sources and Photos previews

File size no longer decides whether Drive offers a supported PDF, Office or
UTF-8 source to Lumen. MOV and other videos are not treated as text documents;
the message names the unsupported type regardless of size.

`lumen_files_read` and `lumen_project_source_read` return at most 60,000 characters
per call, with `next_offset`, `truncated`, proof of version and character range.
Further sections are reached with `offset=next_offset`. For Drive files that are
not attached, the returned `revision` must also be passed.
A changed source requires a restart at section zero. Each section
checks access, conversation audience and version again. An excerpt must not be
presented as a complete summary. A copy attached to a task keeps the whole text,
up to the 8 MB a request to the server takes; an incomplete excerpt is not silently
stored as a complete copy. A reference is read in parts. The context preview shows
the first section.

Originals are copied in 1 MiB buffers to temporary storage and checked against size
and SHA-256. The shared document reader limits parallel processing;
parsers receive no provider credentials, at most 512 MiB of address space, five
CPU seconds and eight seconds of run time per section. Office paragraphs and cells are
released while the XML is read; DTDs, XML entities, macro execution, external relationships
and formula calculation remain excluded. Complex sources can exceed the real
work budget; they then get an error instead of a server crash.

For large originals, Photos creates a working copy of at most 8 MP: the
native raster step (`lumen-backend photo-raster`) decodes and shrinks it
in the shielded process. The existing Go processor still creates the
320/2048 pixel previews. Original bytes, resolution, orientation and metadata
are preserved. The earlier 40 MP / 64 MiB exclusion for previews is gone. Folder/NAS import uses the same reserved temporary storage and also takes larger originals; file timestamps are checked before and after copying.
Person and subject recognition uses the same preparation. Full-resolution and
model-based editing keeps its own actual work budgets.

Decoding stays without network, limited to two GiB of address space and 60 CPU seconds;
the task ends hanging child processes after 90 seconds and on cancellation. Working copies
and temporary originals are removed when the task is left. Copying
keeps a free disk reserve, watches it during the transfer and
publishes only content of the same unchanged released version.

The target size still follows Pillow’s [thumbnail](https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.thumbnail),
with which the working copies were qualified; shrinking uses Lanczos3.
No database migration and no automatic change to originals.
