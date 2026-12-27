# Project conversations

`POST /api/project-collections/{id}/questions` additionally accepts
`project_chat: true`. The journal composer uses this mode directly, without
selecting sources in the chat. Sources are still managed in the sources menu. The
previous mode, its request hashes and normal conversations are kept.

Migration 118 stores in `project_chat_contexts`, for every message, the unique
project ID, project revision, title/notes and at most 5,000 source metadata
entries with versions. It stores no file contents. A mere conversation link is
not a project chat binding; existing general conversations are not reinterpreted
afterwards. Follow-up messages and re-executions inherit the binding from the
authorized original message, never from model text or a new freely selectable
project ID.

With original project write rights, the conversation reference is created in the
same transaction and appears automatically under **Conversations**. Readers are
not upgraded: their conversation stays private and unassigned; the interface
explains this restriction. Source access always needs own shares.

When a bound message is created and before every model call, devices need their
current `projects` share. For older direct references and tool receipts, the
current source area shares of the executing device also apply (`notes`, `drive`,
`tasks`), even after withdrawal before the worker starts. The former
authorization of another device is not inherited. Normal browsers and stored
historical answers stay unchanged; there is no new Mobile project route.

The worker uses the same native OpenCode tool path as ordinary conversations.
The Lumen catalog stays restricted to `lumen_project_read`, `lumen_project_source_read`,
`lumen_project_source_describe`, `lumen_project_tasks`, `lumen_project_task_read`
and the limited `lumen_wait`. Only the purpose “Research” additionally allows
`lumen_web_search` and `lumen_web_read` for public sources.
Catalog and invoke check the project binding independently of the model answer.
General Notes/memory search, Vault, write, shell and file system tools stay
excluded. Personal remote MCP services are usable exclusively after explicit
permission for this project (see [Remote MCP](remote-mcp.md)); project members
inherit no credentials.
Automatic global memory learning stays off; pure text dictations are kept
(in the signed-in browser; device and app sessions have no dictation).
There are no special answers that depend on language or keywords.

The existing context readers check RLS, device shares, AI consent, recipient
group, file version/`context_revision` as well as file integrity. Project-bound
attachments may exclusively be revocable `reference` links; `copy` is rejected
with 403. Normal chats keep their previous copy semantics. Evidence is stored
with source type, ID, version and provenance and is checked again before reuse in
the history. Earlier AI answers are analyses, not independent original evidence.
Read source text has no character limit of its own; the existing tool call frame stays.
When the engine had to summarize a run's history, its result says that details may
have been missed (`engine_trace.shortened`), in every place a result is shown.
Earlier direct reference attachments without a tool receipt are also checked
before the answer that came from them reaches the model again. This removes no
stored answers. An identical question keeps its task ID on an error or detail
reload; changed project metadata creates no duplicate here.

New sources or additional conversations do not revoke the previous snapshot
across the board. The next message takes a new allowed metadata inventory.
A withdrawn original piece of evidence that was already used, or a file in another
version, however, blocks the reuse of its old history. A new conversation with
current versions can therefore become necessary. A note that only changed does not:
a turn reads it as it stands, under the entry its source list gave it
(`project_tool::standing`), and `provenance` names the version that was read.
Project and original rights are checked even after
withdrawal; the stored binding never silently falls back to a general chat here.

Existing readers for files, notes and finished conversations are reused; no new
OCR, arbitrary binary file interpretation, URL downloads or new indexing were
added. Linked Drive folders are resolved through the existing, limited recursive
source path. Unsupported files still need a suitable reader.

This source change alone is no deployment. Migration 118 must be available before
the new API/worker binaries. A way back must not turn stored bindings into general
chats by deleting the table or by continuing to run old unrestricted workers.
The integration operator plans the backup and the rollback of the whole
coordinated state; no automatic down migration.

## New files in the conversation

When a finished project conversation is opened, the server compares the currently
visible file versions with the initial state of the conversation. Direct
assignments and files in linked Drive subfolders count. The offer loads metadata
exclusively. “Later” collapses the notice, “Skip” applies to this version.
“Include now” sends a regular follow-up message with the shown source references
(up to 20 per message). A draft of your own can be sent as the question with it.
An accepted reference is not yet proof of reading.

In open project conversations, the model can open a new file with the normal read
tool when a user question explicitly fits it. For this it has to give the
corresponding wording from the current question. With a fixed source selection,
only the confirmed selection in the client extends the scope. A project inventory
or a pure metadata answer does not count as reading content. The history stays
bound to the existing rights and revision checks.
