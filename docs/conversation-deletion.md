# Deleting conversations

In “Recent conversations”, your own personal assistant conversations have
“Delete”. A short confirmation names the conversation and explains that
explicitly saved memory entries and files are kept. Cancel and Escape close the
confirmation; a successful deletion also removes an open conversation. A draft
that has not been sent yet stays in the input field.

The confirmation also works from the narrow navigation menu. Texts and error
messages exist in German and English. Other people's and jointly owned project
conversations do not offer this action.

## Contract

`DELETE /api/conversations/{conversation_id}` uses the existing session, CSRF
check, device permission for tasks and original read rights. The conversation
list returns `can_delete`; the server checks the rights again.

- `200 {"ok":true}`: all turns and subtasks of your own conversation are removed.
  Repeating with the same identity is harmless.
- `404`: another person's, jointly owned or non-existent conversation; individual
  follow-up turn and subtask IDs are not a deletion target either.
- `409`: at least one turn or subtask is still active or belongs to another
  person. Nothing is removed partially. The person can stop an active answer or
  wait for it to end and then try again.

Continuation and deletion use the same existing write lock. The family is
determined by the existing function `lumen_family`; no new run path is created.

## Storage and visibility

The existing trash concerns files and other object types of their own; it has no
suitable contract for conversations. Ordinary `tasks.dismissed` is not enough:
diagnostics may still read such tasks. Therefore migration 315 adds the boolean
deletion marker `conversation_deleted` with the constant default value `false`
and two read rules. It rewrites no existing records.

A confirmed deletion sets `dismissed` and the marker for the whole family in one
transaction. Conversation and task lists, search, direct retrieval of history,
events and tools, and Lumen's conversation tools hide these tasks.
Notifications and project references to the conversation are hidden as well.
Readers of files keep their existing access to stored result files.

This is a **logical deletion**, not physical destruction of data. There is no
restore action and no new trash. Original rows, explicitly saved memory entries
and files remain in the database or in storage. Ordinary hiding in diagnostics
stays unchanged.

## Checks

`tests/test_conversation_delete.py` checks two people, follow-up turns and
subtasks, lists/search/tools, direct access, kept memory entries and files,
active states, CSRF, repetition and concurrent continuation.
`web/tests/conversation-delete.browser.js` checks the browser path with local
API fixtures, German/English, drafts, keyboard focus and all four themes at
1440 and 390 pixels as well as English at 320 pixels. In addition, the flow has
to be checked with the native backend and a separate throwaway database.
