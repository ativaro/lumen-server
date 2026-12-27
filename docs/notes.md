# Lumen Notes in the server

Lumen Notes shows the accessible notes of the signed-in account, collections,
tags, search and an editor. There is no global project or workspace
selection. Projects can link selected notes as sources; this does not
change their ownership and read rights.

The editor supports structured text, lists and tables. Capture and
links complement the notes. Collections and tags organize content within
the existing access rights.

The approval **Lumen may use this note** is independent of the sync.
Only approved, currently readable notes may be used as AI context.
An approval does not automatically attach a note to every conversation. A revocation
cannot retrieve content already transferred or explicitly attached
copies. Confirmed memories stay in the separate Lumen Memory.

## A note saves itself

In the server interface a note has no save button (`web/src/note-save.ts`): a
short typing pause saves it, at the latest every five seconds while typing goes
on. The editor is never locked; what is typed while a save is under way goes
out with the next one. Each save carries `base` and an `operation_id`, one that
got no answer is sent again unchanged, and leaving the page or the note sends
what is left. The page says "Saving", "Saved" or why it is not saved; a refused
save keeps the text and offers the current state. Memory entries keep their
button.

"Earlier versions" lists, for each writer, the last version of every five
minutes, and any state before 200 bytes or more were taken out. These stay; what
typing pauses left between them goes after 30 days. A save only drops a note from the memory search caches when it
takes a right to read it away (deleted, or closed to Lumen).

## Changed in two places

A note saved elsewhere while someone else was writing takes both changes
(`rust/src/note_merge.rs`, one function for every writer): line by line,
inside a line word by word; where lines were added or removed beside changed
ones, the words they share tell which became which. Different places both hold, the same change
holds once, different text put at one place follows one after the other,
the same words changed give both lines, and a change wins over a deletion.
Where words would slide in front of a new line or a list mark, both lines are
kept instead. A line that one side replaced altogether and the other edited can
come out as one line holding both. Nothing typed is dropped. Line ends at the
very end of a text are no content. One merge has a fixed amount of work; past
it there is no merge (409), never both versions of a large part.

- `PATCH /api/documents/{id}` takes `revision` and, when the writer has it,
  `base` (the `title` and `body` she typed on); without `base` the server
  takes the kept version up to `revision`. Only title and text are merged.
  A writer who is behind and names another collection, another approval or
  another `confirmed` gets 409, as when both changed the tag header
  differently: an old window never moves a note or lifts a lock. A note's
  field that is not sent stays as it is.
- Text is written once per `operation_id`: each version remembers who saved
  it under which identifier, so a save repeated after a lost answer puts
  nothing in twice. A save that changes neither title nor text keeps no
  version and is simply made again.
- A tick from the list counts on the revision the list showed.
- A proposal of Lumen is merged only where the places it changes are still as
  it saw them (a text that keeps none of the note's lines changes all of
  them), both when it is prepared and when it is allowed; it then
  records what it really replaced, so taking it back restores that.
  Otherwise it lapses.
- Memory entries, the bridge routes of the [note sync](note-sync.md) and
  restoring an earlier version still need the current revision.

[Note sync](note-sync.md) · [Account and project model](account-resources.md)
