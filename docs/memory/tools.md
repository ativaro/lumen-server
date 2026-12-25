# Memory tools

Desktop and server can search and list authorized memories, read them in their current state,
propose new entries or corrections, and submit forgetting for review.
Corrections use the same ID and the revision that was read; forgetting is applied only
in the local memory preview or the web task preview. Tools can neither
activate memory nor confirm their own proposals.

Desktop project boundaries come from the working directory of the started MCP process.
The earlier `directory` parameter is still allowed only as an identical compatibility value;
the model cannot select a different project with it. An engine process
for a different working directory has to be started there. Global memories
stay available. Stable assignments across projects are a separate step.

The server binds account and internal storage target to the task. Tool sources additionally store
their revision. After a correction, revocation or with memory switched off, old
tool answers are not handed over again as current context. Tool sources without a version
from before migration 074 cannot be requalified reliably:
this needs a new request instead of silently using old results.

The native HTTP MCP contracts (reading, proposal, human approval, forgetting,
fresh follow-up request, rights and lost response) are tested synthetically.
Since the source contract of 2026-10-22, the native path uses the currently authorized
server app catalog; there is no opt-out any more. Device,
project, code and learning rights are not extended by this; see
[native execution contract](../native-memory.md). A real model qualification
and production activation are separate steps.

## Real check of the extended tools

2026-10-08: `tests/test_native_tools_live.py`, OpenCode 1.18.34 and
Ollama Cloud / DeepSeek-v4.1-flash, synthetic account with memory explicitly
activated. Native skill loading, search, full read, correction of the same
ID, forget proposal, approval and a repeated empty search from fresh sessions
passed (60.37 seconds). No private content in the test. Only this checked
model configuration is thereby qualified for this flow. That was a model qualification of the opt-in path of the time; the current
source contract uses the native default path described above. This is no
renewed confirmation of an installed version.

Approved server notes now use the same Unicode/hybrid search core as the
memories. Before ranking, current resource rights, audience, deletion status and AI approval
are filtered, then approval and revision are checked again. The note index and the memory index
are separate; on the server they share the permanently loaded search service,
on the desktop the local model process. Both paths keep to the permission boundaries. Changes
or revocation also remove note vectors. Without an installed model, the
shared text search stays available. Note tools need no additional approval
of personal memories; the existing explicit note approval remains decisive.

## Context sources in the conversation

The current desktop request shows its context sources after sending.
Account-wide sources open the shared server editor, deliberately local sources
the local memory editor. Forgetting uses the respective revision check
and approval. When the conversation changes, the list is cleared. The paired retrieval
uses the current server set and validates it again before sending;
the old periodic read mirror is not used as conversation context.

From migration 075, the server stores only the ID and revision of the prepared context
on the task. Native tool sources extend this list from the existing
tool receipts. `GET /api/tasks/{id}/sources` checks current access,
approval and version; forgotten or revoked sources keep no additional
title or text cache. The list does not prove actual use in the answer.
Automatic context covers at most six memories and four approved
notes, each with limited excerpts; explicit attachments stay separate.
A change or revocation of a context source also stops the reuse of a
previous answer in the follow-up task. A new request reads the current state.

Checked: 25 server contract checks (one additional real model search stays
opt-in), 24 native checks; browser path open source → correct → show changed
version → forget. For the full database restore see
[sync.md](sync.md). Historical personal intermediate state of 2026-10-08 (see installation.md);
project context and full retrieval parity remain open.
