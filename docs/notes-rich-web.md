# Lumen Notes: format directly

The server interface edits the formatted note text directly. Select text and choose Bold, Italic or Underline; headings, lists, tasks, quotes and tables can be edited directly. Links are edited through a labeled input field. Undo/Redo and the keyboard shortcuts are kept within a note. The normal view contains no Markdown source text and no preview toggle.

A note saves itself in typing pauses ([Lumen Notes](notes.md#a-note-saves-itself)). Version check, conflict errors, write rights, tags, export and device sync use the same note text unchanged. YAML metadata is hidden; a tag change keeps the cursor and the text undo. A newly loaded outside text resets the local undo history. Saving or a rejected write attempt does not reset it.

Tiptap/ProseMirror manages input, selection and undo. Markdown remains the storage format. Unchanged blocks keep their original spelling. A structure comparison before editing is released protects unknown syntax: images/embeds, HTML other than underlines, footnotes, reference definitions, comments and block IDs are kept as atomic content blocks. These special blocks can be selected or removed as a whole; their inside cannot be edited on the web yet. Wiki links show their label and keep their original target. Images are not loaded automatically from outside URLs. Underlines use `<u>…</u>` like Desktop.

No new workspace concept, no change to the API, rights or database schema. The shared editor component is also used in the existing memory view.

## Acceptance

`web/tests/note-rich-document.ts`: 82 browser codec checks (unchanged bytes, isolated paragraph change, CRLF/metadata, tables, tasks, mixed links, underlining and protected import content).

`scripts/check_note_editor_browser.cjs`: isolated component check through the Playwright CLI, StrictMode, formatting, tasks, tables, undo/redo, tags, reopening, write protection, German/English, 320/768/1024/1440 pixels.

`scripts/check_notes_rich_page.cjs`: the complete Notes page with a synthetic account and fully intercepted API requests; saving with revision, conflict without loss of the draft, tags, switching and cancelling, responsive display. Can run against staging or production with identical checked assets, without reading or writing real account data.

Both scripts expect `LUMEN_PLAYWRIGHT_CLI` and `LUMEN_BROWSER_TEST_URL`; the browser uses only an isolated test profile. After Ctrl+End, the regression test waits for the browser to take over the selection before the next key is sent; then the actual insertion point is verified. The note list also shows a cleaned text preview without YAML header or Markdown characters.

## Calm page, open items, Discuss with Lumen (2026-11-20)

Following the approved click design: search field, list header, switcher, editor header, footer and list rows have fixed heights. A click on a collection only changes the content of the list; the previous list stays until the new one is there, and the open note including its unsaved draft stays open (no question back when switching collections). Each collection shows its count. Lumen’s access to the collection is a badge in the list header, the AI access of the note a badge in the editor header; renaming or removing a collection, moving the note, export and removing are in menus (shared building block `web/src/menu.tsx`, also used by Drive). “New” has a menu for daily note and preset; the daily note does not change the selected collection.

**Open items:** `rust/src/note_checklist.rs` reads the checklist items of a note (`- [ ]` with text; empty boxes, code blocks and the YAML header do not count). List and single responses for notes carry `checklist: {done,total,open:[{line,text}]}`; from these come the counter “x of y done” and the view “Open items”. `POST /api/notes/{id}/checklist` with `{revision,line,done}` ticks off exactly one line, with the write rights and the revision protection of normal saving (a tick on an older revision is merged with what was saved since; 409 for a line without an item). No AI, no schema.

**Discuss with Lumen:** A sheet over the editor creates a normal task (`POST /api/tasks`, the note as a reference in its stored revision) and shows the work steps and the existing proposal view (`web/src/proposals.tsx`) including Apply, Decline and Take back. The pre-worded requests are only texts for the model. Without AI access to the note there is a hint with a button to allow it; unsaved changes must be saved first. If the user has chosen “Apply note edits automatically” for the collection, a proposal can be applied by this rule as before; the request explicitly asks for a preview.

`web/tests/notes-design.browser.js`: a Playwright callback with intercepted API requests; measures that position and size of columns, headers and footer stay the same while clicking through the collections, and checks counters, menus, open items, the sheet and narrow views. `tests/test_rust_note_checklist.py`: evaluation, ticking off, revision and rights against the Rust backend.
