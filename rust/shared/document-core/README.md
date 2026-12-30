# Lumen document core

Lumen's own document reader and PDF writer in Rust, without Qt, a server or an office suite.
It is the only PDF engine of Lumen Desktop: Reader, Files, search, the knowledge index, text
recognition, the PDF workshop and PDF translation all go through it. The installer and the Arch
package build it with `native/build-document.sh` from the frozen sources in `vendor/`;
`files/lumen_office.py` finds and starts it.

## Commands

`lumen-document office <file> [--label German=Translation]...` reads `.docx .docm .xlsx .xlsm
.pptx .pptm .odt .ods .odp` and prints `{"title": ..., "sections": [...]}`: one HTML section per
document, sheet or slide, with headings, emphasis, lists, tables and pictures. Pictures are
referenced by their name inside the file; nothing outside the file is read. XML entity
declarations, encrypted parts and oversized archives are refused.

`lumen-document pdf-info <file>` reads a PDF's structure (`src/pdf.rs`): syntax, cross-reference
tables and streams, object streams, the stream filters, the page tree, document information and the
outline. It prints page count, title, outline and, per page, its box and a checksum of its decoded
content. A file whose cross-reference is missing, cut off or wrong is read from its objects, as
other readers do; bytes before the header and lines behind the end are passed over.

`lumen-document pdf-words <file> <first page> <count>` reads the words of pages with their
positions (`src/text.rs`): fonts with their widths, encodings and ToUnicode maps, embedded Type 1
programs (`src/type1.rs`), Type 3 fonts, the text operators, forms, inline images, layers and
replacement text. A glyph name is read by the rules of the Adobe Glyph List; a character nothing
names reads as U+FFFD, and a glyph the font lacks is left out of the picture, neither refuses the
page.

`lumen-document pdf-render <file> <page> <scale> <png>` draws a page (`src/render.rs`): paths,
text as glyph outlines, pictures (JPEG, JPEG 2000, CCITT fax, JBIG2, Flate and the other filters),
colour spaces with ICC profiles, forms with transparency, knockout and grey groups, soft masks,
clipping, shadings including radial ones between any two circles, shading and tiling patterns for
fills and lines, Type 4 functions (`src/calculator.rs`) and annotations. Large pages are drawn in
bands on several processor cores. A picture whose data are damaged or end before its last row is
refused with its page, not drawn in part.

`lumen-document pdf-reader <file> metadata | page <index>` is what the Reader asks: page count,
title and outline, and for a page its words and its picture as PNG. `pdf-cli text|info|render` is
the same for Files, search and the workshop.

`lumen-document pdf-export` writes a new PDF from a JSON request on standard input
(`src/write.rs`): pages copied, reordered and turned, redactions burnt into rasterised pages, and an
invisible text layer from Tesseract. Sources may be encrypted when they open without a password.

`lumen-document pdf-translate` finds the text blocks of a PDF and writes a copy with translated
text set in their place (`src/translate.rs`): styles from the source spans, shaping, line breaks
and shrinking down to 60 % to fit, embedded TrueType fonts with a text map.

`lumen-document blocks <format> <scratch> [<first page>]` is what the Lumen server reads of a
document (`src/blocks.rs`). The document is standard input, a regular file that is never opened by
name; `<scratch>` is a private folder, the only place written to and empty again afterwards.
`<format>` is one of `text pdf image wav docx docm xlsx xlsm pptx pptm odt ods odp`. Pictures are recognised in
the languages of `LUMEN_OCR_LANGUAGES`, Tesseract's list (`fra+deu+eng`); without it in German and English. JSON lines are
printed as they are known: `{"info": ...}` with the page count of a PDF or the header of a WAV file,
`{"text", "location", "method"}` for a block of text, `{"blank": page}` for a PDF page without
any and `{"unread": page, "detail": message}` for a page the core can neither read nor draw; a page whose
recognition ran out of its time is said the same way with `"late": true`. The pages after either are
still read. Text files are decoded as UTF-8, as UTF-16 with a byte-order mark, and as Windows-1252 where
bytes are not UTF-8. PDF pages are read from `<first page>`, counted from 0; a page whose text layer
is missing or unreliable, or that is a scan under a few words, is drawn and recognised by
Tesseract. Both `blocks pdf` and `pdf-cli text` list one entry per visible form widget
in page annotation order. Each entry uses the PDF tooltip (TU) or field name (T) if available;
a group's tooltip does not replace the names of its fields.
The name may be a technical identifier that never appears on the printed page.
Radio buttons and grouped checkboxes include their option when the PDF supplies one.
If the appearance differs from the stored text, both are shown, visible text first.
When the form requests new appearances, only the stored value is used; a button whose value
names no state keeps the state it shows. Passwords are omitted.
Pure XFA forms get a notice.

The printed layer determines whether recognition runs, even on a page containing only fields.
Recognition keeps visible answers beside scanned labels, provided the field chain is complete
and contains no password flag. Descendants of password fields are excluded even when their
parent links disagree. A value can occur in the recognised text and again in the form section.
Desktop search and import use `pdf-cli text --ocr-plan` and `render --for-ocr`. When the additional
entries would exceed `--characters`, the command returns the printed pages with a notice instead.
If even the notice would exceed the limit it goes to standard error. Printed text over the limit
still fails the import. If recognition pushes the result over the limit, import requests
a smaller text budget and reuses the cached recognition with the new plan.
Positioned words, ordinary page images, translation spans and PDF export do not use the form text.
The private index check `blocks pdf-forms` reports only whether the PDF has widgets or XFA.
It reads the structure without decoding page content or running recognition.

Office files give located paragraphs, table rows, cells and slide text, then the text
recognised in embedded pictures. Desktop search uses the same text, with formatted Excel
values. OpenDocument headers and footers are drawn from page styles used by the body.
The reader does not paginate, so the successor of a used page style counts as used. It also
reads comments and Calc notes as notes, each slide header and footer declaration in use once and
speaker notes linked from the slides. A damaged `styles.xml`, speaker-note page or Word header,
footer or note part is left out of the reading; `replace` then changes nothing in that `.odt`
or `.docx`. Pictures, also HEIC, AVIF and JPEG XL,
are told by their first bytes and normalised by ImageMagick and `djxl`, up to 128 megapixels. A failure is the last line,
`{"error": code, "detail": message}`, with exit code 1; the codes are `password_required`,
`parser_unavailable`, `resource_limit` and `parse_failed`.

`lumen-document view <pdf|image> <scratch> <page>` writes the picture of a page, counted from 1,
as `<scratch>/view.jpg`, at most 1600 pixels long and 90000 bytes large, and prints
`{"width": ..., "height": ...}`. ImageMagick encodes the JPEG.

`lumen-document replace <file>... --search <text> --replace <text> [--count-only] [--whole-paragraph]`
changes text in `.docx`, `.odt` and plain text files such as `.txt`, `.md` and `.csv`.
Name each file separately. The search is literal and local. In text files a paragraph is a line.
Only the matched bytes change. The byte-order mark and line endings stay intact.
Valid UTF-8 takes precedence. Otherwise Windows-1252 punctuation identifies that encoding.
Without such bytes the writer uses the shared Latin-1 range. The charset an XML or HTML
file names for itself is kept. A file that is mostly UTF-8 with a few other bytes, or a
replacement that cannot be encoded, leaves the original untouched.

In Office files the search follows the text of each paragraph across runs or spans.
Each tab and each space counts as one character. A match cannot cross a line break.
A text box, a footnote or a table cell is a paragraph of its own. The parts read are the body, headers, footers, footnotes and endnotes of a `.docx`,
and the body and active headers and footers of an `.odt` (`content.xml` and `styles.xml`). Comments, tracked
deletions, field codes, attributes, metadata and every other entry are left alone. A hit takes the
formatting of its first run; the other runs lose only the hit's characters, and a run that becomes empty
stays in place. `--whole-paragraph` finds only a paragraph that is the search, apart from the spaces
around it, so that "Lindenweg 12" is not found in "Lindenweg 120". Text must be given exactly (case counts).
A hit that starts with a tab or a `text:s` element is refused.

Per file one line is printed, `<file>: vorher=<hits> ersetzt=<hits changed> danach=<hits found again in the
written file>`, then `Summe: ...`; `--count-only` prints `vorher` only and changes nothing. A file without
a hit is not written at all. Otherwise the new package is written beside the file, entries that did not
change are copied byte for byte in the same order and compression (`mimetype` stays first and stored), the
copy is read back (every entry, the reader of `office`, a second count) and only then renamed over the
file, with the permissions it had. A file that cannot be changed (another suffix, damaged, a link, signed,
with macros, encrypted, a part too large, an unsafe path in the archive) is reported with its reason,
stays as it was, and the exit code is 1 when the others are done. So it is when `danach` is not 0,
unless the replacement contains the search, where more hits are expected. `--search` does not change
spreadsheets; `--cell` does.

`lumen-document replace <file>... --cell <Blatt!Zelle> (--text|--number|--formula) <value> [--cell ...] [--count-only]`
changes cells of `.xlsx` and `.ods` files (`src/cells.rs`). A cell is named as `blocks` shows it (`Blatt!B2`
in `.xlsx`, `Blatt!R2C4` in `.ods`; both forms work for both kinds, a sheet name may stand in `'quotes'`).
The type is said, not guessed: `--text` (an empty text empties the cell, a line break gives a second line),
`--number` (a dot, no thousands separator) or `--formula`, in `.xlsx` as in Excel without translation
(`SUM(B2:B4)`, commas; newer Excel functions need their `_xlfn.` prefix), in `.ods` as `blocks` shows it
(`of:=SUM([.B2:.B4])`). There is no date type: give a formula (`DATE(2026;1;31)` in `.ods`, `DATE(2026,1,31)`
in `.xlsx`) or the serial number into a cell that has a date format.

The cell keeps its style (a number also keeps being a percentage or an amount of money in `.ods`), its comment
and its merged range; a cell that did not exist takes the style of its row or column, and repeated rows and
cells of an `.ods` are split only as far as needed. Parts of the package that the change does not touch stay
byte for byte. Because a changed value makes saved formula results wrong, **every** saved formula result of
the file is removed, the workbook of an `.xlsx` asks for a full calculation, and a calculation chain that
would name a cell without formula is dropped. A spreadsheet program computes the results when it opens the
file; until it is saved there, `blocks`, previews and other readers of saved results have no value for these
cells (`blocks` shows the formula).
The result line says how many were removed.

Per cell one line is printed, `<file>: <cell>: vorher=<held> ersetzt=1 danach=<held in the written file>`;
`--count-only` prints `vorher` only and changes nothing. The line reads a cell as `blocks` does: in `.ods`
`vorher` can show a number with its format (`120.00 EUR`, `09.12.2025`) and `danach` the bare number that was
written; the format stays, so the unit or the date is not to be added as text. There a line break also reads
as a space and a run of spaces as one. All cells of a file are changed or none, and writing
is the same as for text (copy, read back, rename). Refused with the reason, the file unchanged: a sheet that
does not exist, a cell covered by a merge (the message names its first cell), a cell inside a matrix formula
or data table, the header or totals row of an Excel table, a cell that carries the shared formula of other
cells (also when the same call names those
cells later), a formula in the notation of the other kind or with open quotes or brackets (nothing else of a formula
is checked), and `.xlsx` rows or cells without an address. Not done: adding sheets or tables to an existing
file, formats, inserting or deleting rows, growing an Excel table over a row written below it, and
recalculating pivot tables, chart caches or preview pictures.

`lumen-document create <file.xlsx|.ods>` makes a new spreadsheet from one JSON object on standard input
(`src/create.rs`; `create --help` shows the format with an example that the tests run):
`{"sheets": [{"name", "header", "columns", "rows"}]}`. `rows` are the sheet's rows from row 1; a cell is a
string (always text, also `"=A1"` or `"12"`), a number, `true`/`false`, `null`, `{"date": "JJJJ-MM-TT"}` or
`{"formula": "...", "result": ...}`, the formula in the notation `--cell --formula` takes for that kind of
file. Functions newer than the file format get the prefix they are stored with, else a program shows
`#NAME?` (`cells.rs`, for `create` and `replace --formula` alike; `LET` and `LAMBDA` are refused in
`.xlsx`; the lists are what LibreOffice needs, tried name by name). Formulas are stored as ordinary ones,
not as array formulas: array arithmetic such as `SUM((A1:A3>1)*B1:B3)` gives an error and `UNIQUE`, `SORT`
or `FILTER` show only their first result; `SUMPRODUCT` and `SUMIFS` work. There is only the
form a table needs: `"header": true` makes row 1 bold on grey, columns are as wide
as their content, and `columns` names one number format per column (`integer`, `decimal`, `percent`, `date`,
a currency code such as `EUR`), which cells added later take over. No charts, merges or templates.

A formula without `result` has no saved value until a spreadsheet program opens the file. A given `result`
is stored as the saved value and **not checked**: LibreOffice shows it as it is, without recalculating
(an `.xlsx` asks for a full calculation, which Excel does; LibreOffice does not), so does `blocks`. An
existing file, also a dangling link, is never overwritten. The package is written beside the target, `blocks`'
reader must find every cell in it, and only then does it get the name; a file that has the name already is never
replaced. The receipt names per sheet the range and the cells written and read, with their
types, up to 20 formula cells, the number of results taken over, and texts with digits in a column that has a
number or date format. An unknown JSON key, a wrong date or sheet name (Excel's rules, for both kinds),
`.xlsx` dates before 1 March 1900 and requests over 16 MiB are refused with the place, and nothing is created.
`blocks` shows dates of an `.xlsx` as serial numbers and booleans as 1 and 0, as for any such file.

Encrypted files open with the standard security handler, revisions 2 to 6 (`src/security.rs`); a
password reaches the program on standard input when `LUMEN_PDF_PASSWORD_STDIN` is set, and
revision 6 prepares it with SASLprep.

Error messages are the German source texts, which the caller translates. What the core cannot
read, draw or write is refused by name; nothing else is asked to try.

## Checks

```bash
python3 check-licenses.py
cargo fmt --check
cargo clippy --locked --release --all-targets -- -D warnings
cargo test --locked --release
```

`tests/replace.rs` starts the program on small packages built there and reads them back (text and cells),
and creates tables, reads them with `blocks` and changes them with `replace`.
The apps' behaviour is checked end to end through this program by `files/test_lumen_pdf*.py`,
`files/test_workshop.py`, `files/test_translate.py`, `files/test_reader.py` and
`files/test_lumen_office.py`.

## Dependencies

Only licences that can be used freely without buying or separately licensing them are accepted
(MIT, Apache-2.0, BSD, Zlib, ISC and the like); `check-licenses.py` fails on anything else.
A part without such a building block is written in this crate. Direct dependencies: `roxmltree`
(XML tree), `zip` (archive, Deflate only), `flate2` (Deflate), `ttf-parser` (font tables),
`tiny-skia` (rasteriser), `zune-jpeg` and `jpeg-decoder` (JPEG), `hayro-jpeg2000` (JPEG 2000),
`hayro-ccitt` (fax images) and `hayro-jbig2` (JBIG2 images),
`moxcms` (ICC colour management), `rustybuzz` (shaping), `unicode-linebreak` (line breaks),
`stringprep` (SASLprep), `md-5`, `sha2` and `aes` (primitives for encrypted files) and `libc`.
