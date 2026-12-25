# Lumen: native memory tools

This document describes the source contract of 2026-10-22 for the native
default path of normal assistant tasks. Earlier acceptances are marked off below
as historical evidence; they prove no installation and no renewed
live model acceptance. The personal switches are described under [server learning](memory/learning.md).
The native path is the only path of normal assistant tasks with tools.
The historical name of this document does not restrict the current catalog to memory tools.

## Flow and places in the code

`rust/src/taskexec.rs` (`connected`) chooses the native path for assistant tasks with activated tools,
also when the person has handed services to the task (for their tools see
[service access](service-access.md)); for routines the task permission applies (`mcp_tasks::tool_connection`).
The follow-up learner is not moved to a different execution path by this.

`rust/src/engine_process.rs` starts its own temporary engine profile under
`engines/<user>/account/native/<run-id>` with the ordinary
`skill` tool and one MCP server. The approved skills `lumen-memory`,
`lumen-audio` and `lumen-service-access` are discovered as fits the task.
The engine carries out the model and tool
steps itself.
Lumen’s system text is in this profile as `config/lumen-system.md`, which the engine reads before each
model step (`instructions`). So it keeps applying even after the engine has compacted the session.

`rust/src/tool_dispatch.rs` publishes the same currently authorized
server app catalog as its `catalogue`, including
for example diagnostics, system status and routines. There is no second rigid
subset. Listing and calling check the existing device, memory,
project, code and task rights; `execute` checks them again at the actual
execution. Code file tools do not appear outside their
existing private code task. This claims no availability of all
local desktop tools on the server. Vault requests
do not carry access values into the model and need their own explicit
permission step.
A server-generated access token binds the connection to exactly task,
generation and account. The internal storage target of the task serves the existing
access and recipient check; it is not a global product context and not a
model parameter. The sandbox allows the assigned tool port and the
explicitly configured ports of personal remote MCP connections;
[service limits and revocation](remote-mcp.md) apply in addition. The access and
the temporary profile end with the run.

The native skill loader uses OpenCode’s normal ripgrep subprocess.
For this, the starter (`lumen-backend isolate`) allows, in this native path only, already
connected AF_UNIX-SOCK_STREAM pairs as process pipes, optionally with CLOEXEC/NONBLOCK.
Datagram and SEQPACKET pairs and the normal creation of Unix sockets stay
blocked. This narrower boundary is possible from Landlock ABI 6 and was checked on the
Talos kernel with ABI 7; the earlier broad socket pair permission needed ABI 9.
Existing and offline paths keep their complete socket pair block.

The memory tools in `rust/src/memory_tool.rs` check the target and the rights in the current run.
They use the same check and the same write operation as proposals that have already been allowed.
A correction requires the expected revision. Under the answer, the web shows
the still valid change with “Take back”. A change made in between takes precedence.

For old proposals, the previous rights and the deadline of seven days still apply.
If a target reaches more readers than the conversation,
the proposal stays manual and shows a publication notice. A readership extended only
after an unmarked preview was created requires a
new proposal (409). Account-wide read rights allow no automatic passing on.

## Context and cache

Stable agent instructions, skill description and persona are separated from changing
task data. Each run gets at its start the memories that fit its
task (at most six, together at most 12 000 characters, `MEMORY_CHARS` in
`rust/src/taskexec.rs`; for each memory its text up to 1 900 characters, not the excerpt of the
search model), and has the memory tools besides; nothing is put in front
across the board. A guide is a memory of type `solution`
([server learning](memory/learning.md#own-guides)). The rights of the run apply: nothing with memory switched off, without
the device’s memory right, in a member’s run in the shared stock, in project conversations
and in workflow steps that only read local content. Memories passed along
do not count as private data that has been read (except one that itself contains outside content): an unattended run
keeps its services and the network with them and outside content ([acting](acts.md)); notes passed along count. A memory that has only been changed
ends neither run nor conversation; a deleted or withdrawn one ends both,
even if the run would continue in its engine session, and the task says so and
that a new conversation begins (`MEMORY_GONE`). Notes are passed along only to a run
without tools; the others search for them themselves.
The tools use `rust/src/memory_retrieval.rs`: limited text search with
paging and a local meaning model. Supported server packages ship
the checked model including the pinned ONNX Runtime library already under `/opt/lumen-memory`;
the native worker loads it at start in its memory budget (`rust/src/worker/encoder.rs`).
There is no download in the process. The model stays loaded between requests;
API and worker use the same private Unix socket under the data directory.
The model runs in the worker process itself; after a worker restart it is loaded again.
An explicit `LUMEN_MEMORY_HOME` takes precedence (tests, own builds); there is no
setup at run time on the server. When the package is used, the model lock is
on the shared data volume; API and worker together load at most one
search model. Frame, time and source limits apply per request. The model process
receives no database access. Authorized snapshots are prepared exclusively in the
caller under the existing ACL lock; before each
index step, the service checks revision and digest. Revocation thus also voids waiting work.
A limited background section continues the index; search requests have
priority. Missing or faulty services keep text search.
Memory settings and AI approvals are not activated by this.
The desktop has its own local search; the server encoder is native
(`rust/src/memory_encoder.rs`), the Python service `memory_service.py` has been removed.
The standard image is built on a supported Linux x86_64 AVX2 build host;
otherwise the build aborts instead of shipping an incomplete search package.
The database supplies
sources that are currently accessible and approved for AI; for shared answers,
unsuitable candidates are excluded before ranking and paging.
Revision, consent and rights are checked again before use. The
search cache is under `memory-index/accounts/<user>`; revocation also invalidates
the retained old caches. Cache hits grant no additional read rights.

Engine and provider take over their normal prompt caching. `tasks.engine_trace`
(migration 068) stores native tool states, loaded skill names and the
reported token values. It stores no additional source texts or credentials.
Missing usage data is unknown; zero is no proven hit. The cache replaces
neither the database nor context limits. Reuse between independent
runs depends on the provider and is not derived from hits within one run.

## Ways to check the current source contract

- `tests/test_native_tools.py`: real MCP HTTP transport, wrong or expired
  access, another account, source revocation, generation, role and device, identical
  repeated call, competing previews, unclear write outcome and
  cleanup after a failed engine start, default activation/opt-out,
  the complete authorized catalog including schemas, real system status and
  rejected device, project, code and unknown tools.
- `tests/test_sandbox.py` and `tests/test_native_pipes.py`: real kernel check of the
  single tool port; other task, API and database ports stay blocked.
  Only connected stream pairs are permitted. Foreign named or abstract sockets are
  not reachable before and after `fork`, close and shutdown; a pair does not become
  a listener reachable from outside even after bind/listen.
  Optionally, `LUMEN_LIVE_NATIVE_MODEL=opencode/<model>` explicitly chooses an
  OpenCode model for the synthetic check; there is no automatic fallback.
- Browser: German and English preview, unfolding the previous content,
  adoption and reading back of the same ID with revision 2 and changed content.

`tests/test_account_assistant_context.py` adds account-wide RLS and approval checks,
shared sources with private search candidates, extension of recipients before and after a
preview, and withdrawal of access before approval or reuse of source evidence.
Backend and browser checks were carried out for the account candidate;
a new external model inference is not part of this evidence.

## Historical native acceptance of 2026-10-08

The following model, cache and test figures refer to the opt-in source state of that time,
before the account conversion.

With OpenCode 1.18.34 and the existing Ollama Cloud connection
`ollama/deepseek-v4.1-flash`, the live test passed in 15.47 seconds on Landlock
ABI 10. Both runs loaded the skill successfully through the native tool.
The first run read the confirmed travel preference and created the correction
“bus → train” for exactly its existing ID. Until the preview was adopted, the
memory stayed unchanged. A new engine process and a new session then read
“train”; there was still exactly one memory. Access and private
engine profiles were removed at the end of the run. Only synthetic data
was used; the production provider configuration was only read.

The engine reported 1,536 and 2,048 cache tokens read in the correction run, and 1,398 and 1,974 in the
retrieval run. The first model step of both runs reported
zero cache tokens each. This proves cache use within the runs, not
reuse between independent runs.

This evidence applies to the checked flow and this model configuration.
The local `Qwen3 4B Instruct Awq` skipped the skill even when explicitly
asked and stays unqualified. The free OpenCode models checked in addition
refused access with HTTP 403. There is no
automatic model switch and no special solution simulating model abilities.

233 regression tests passed, 15 opt-in cases skipped; the real
DeepSeek test was run separately and passed as well. Build, Ruff and
the browser check passed. The independent code review cleared the opt-in source state
including the native process pipes after the findings were fixed; a
production installation has not happened with this. Local evidence:
`.runtime/native-memory-tests-final.log`, `.runtime/native-memory-deepseek-live.log`,
`.runtime/native-memory-ipc.log`,
`.runtime/native-memory-browser.log`, `.runtime/native-memory-preview-de.png`
and `.runtime/native-memory-applied-en.png`.

## Native interfaces used

- [OpenCode Agent Skills](https://opencode.ai/docs/skills/)
- [OpenCode MCP servers](https://opencode.ai/docs/mcp-servers/)
- [OpenCode server API](https://opencode.ai/docs/server/)
- [Skill tool of the pinned version 1.18.34](https://github.com/anomalyco/opencode/blob/v1.18.34/packages/opencode/src/tool/skill.ts)
- [Landlock: network and Unix socket isolation](https://docs.kernel.org/userspace-api/landlock.html)

No model training, no skills written by the model itself, no
own KV cache and no automatic extension to other apps or rights.

## Use of server-side semantic search

`memory_retrieval.documents()` combines AI searches for approved notes and
confirmed memories. `lumen_notes_search` and
`lumen_memory_list` use them through native tools, the MCP server catalog and
mobile tasks. The structured worker recall uses the same adapter,
as does `/bridge/knowledge-context` for paired desktops. Empty queries
page through without a meaning rating. Existing device and area rights apply.

Normal search fields in note lists (`/api/documents`), the search across all apps
(`/api/search`: Chat & Meet, Notes, memory, Drive, email, calendar, projects and tasks) and project and resource lists
(`rust/src/project_collections.rs`) remain text search. The service adds no semantic file or project
indexing. The local offline search of the desktop keeps using its own
search process; it is not changed over by this server service.

The shared search uses the existing
resource search path `project_sources::matching` for the new areas. It searches stored
mail subjects and addresses, stored calendar texts, project names and
notes, as well as Inbox task titles, project tasks and visible tasks.
Mail bodies and externally stored Inbox task texts are not loaded in the process;
there is no provider request and no new index. Time filters refer to the
timestamp of the existing metadata search (for mail the first storing,
otherwise the last change). The existing row rights apply before every
output; archived projects and tasks, deleted events and revoked
mail accounts are left out. Tasks additionally pass the same reader
with source and app rights as their detail view; internal background tasks
stay hidden as in the task list.

`lumen_notes_search` uses the same
resource search path on its first non-empty search page. The additional hits appear only for a private
target and with the existing area and device rights. Their `kind` and
parent IDs lead to the existing read tools and web detail views.
The agent again uses `lumen_memory::Ranking`: already matching parts
of a multi-part query or related word forms deliver hits, the best
first. For each area group (projects/project tasks, Inbox, tasks), the
newest 5000 readable entries are rated with up to 20,000 characters of text (for project tasks
plus the project name), and then
at most ten hits with short excerpts are returned. The browser search
keeps its literal filter over all search words and the order by date.
Resource hits are not bound as Notes sources; Inbox content stays outside content, as with the existing
read tools. `offset` still counts only notes; the semantic search for
notes and memory is kept. There is no additional tool.
