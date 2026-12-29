# Lumen Code: block runs on the server

This source contract belongs to the extension of desktop/server parity. It is not
evidence of a publication; combined UI acceptance, staging and production
have separate approvals and records.

Saved v2 blocks keep their data, IDs and run states.
New v3 plans use the same Code collection and `code_block_runs`. The additive
migration `116_code_v3.sql` adds only private trigger configurations.
Existing storage/ACL compatibility does not become a new product model.

## Inputs and execution

A v3 start contains a typed JSON value in `manual.config`: text, an
explicitly selected context reference, inserted message or appointment data,
or a Lumen project with its collection revision. Message and appointment are
inserted data; they do not claim a live Inbox or calendar connection. Sources
use the shared `ContextRef` and `context.read`, including its
limited Office/PDF reader and explicitly selected conversation entries.
There is no interpretation of local paths, folder names or networks.

Project sources contain only the project basis and task status metadata. They do not
implicitly read attached materials or task notes. Collection revision,
`project.changed` cursor and a sorted signature of task/kind/done status/
last task status remain separate records. A non-empty set of active tasks
is `completed` if all manual tasks are done and all other tasks
have last finished; otherwise `open`. This also detects worker completions without
an additional project change event. Its own result actions update
only their known changes, so that they do not retrigger themselves.

AND/OR/NOT, several paths, AI check, text filter, limited repeats and waiting
work with saved contexts. A transition locks the entry before the run, checks
the plan revision and current source rights and saves its checkpoint. AI is
its own `text_transform` task without tools. A waiting parent task
occupies no worker slot. The real `rerun_of` chain of an AI child is also
checked again against the original run, cancellation, plan and sources before the model.

A Lumen step is an ordinary run with tools. It hands on the last message of that run, not what
the run said on the way. Where a mail, an appointment or a service brought the source of the block run, where a
saved source is not surely the person's (a shared project or one holding others' words, to-dos of it, a
conversation that read foreign content, a note, file or web link others may have written, an Inbox to-do), or an
earlier step of the run read foreign content, the step counts as having read it
([Tools](assistant-tools.md#where-content-comes-from)). An address in the saved instruction itself still opens: that
text is the person's, as the text of a routine is. An instruction that a run wrote after it had read foreign content
(`lumen_code_prepare`, `lumen_inbox_rule_prepare`), and one a program on a paired computer wrote, is not hers: its step counts as having read it, also after she
saved the flow with that text unchanged or put an earlier version of it back; a text she changed is hers
(`definition.foreign_steps`: the server writes it, what a client sends can only add to it). A change such a step,
like any other, may only propose waits until the person allows it, and the run waits with it
([An automation waits for the person](code-automation.md#an-automation-waits-for-the-person-2026-12-26)).

What a flow itself writes into a note, a project or a project task counts as the person's only where the run knows
that all of it is (`run.value.foreign` is `false`, `code_v3::surely_hers`): it starts from stored content that carries
her mark (notes, projects and their to-dos, conversations, saved links) and no step read foreign content. It stays
foreign, as before, with any of these: words that stand in the block itself (typed or pasted), a mail, appointment or
service from outside, a file (also one a run saved), a Code tool step, and every version 2 flow. The flow itself has
to say it too: `code_library.surely_hers` is written where a flow is made, true where its maker had read nothing
foreign, and a run or program that had read some takes it away where it writes more of the flow than the instructions
of its Lumen steps (those are `foreign_steps`). It never comes back, and flows saved before the column existed
(migration 463) do not carry it, so what they write stays foreign.

Test runs read sources and really run AI, but create no result file,
note, task or notification. Real result actions use a
stable key made of run, block and nested iteration. Repeating
and resuming therefore produce no second output of the same iteration.
Notes outputs are by default not shared for further AI use.
Write targets keep their existing role and recipient circle checks.

Manual v3 runs continue on the server after the browser is closed. Pausing,
resuming, confirming and cancelling use the current run revision. A
human confirmation is never given by a conversation tool. Errors
remain stored with their cause. Old versions are not continued under new plans;
an explicit cancellation keeps their previous results.

## Starts, editing and limits

Automatic starts are schedules as well as changes to exactly one selected
Drive version family or one selected project. A file event freezes
family, concrete new file ID, version and SHA. Rights on the original and on the
current head are checked again. There are no name or folder wildcards and no
automatic extension to other files. Repeated clock times of an
interval differ by their UTC instants; calendar starts keep the existing
one-time wall time semantics and their explicitly chosen IANA time zone.

A condition reads `hour` and `weekday` in the zone of the person who saved the flow (Settings → Me →
Notifications and quiet hours), kept in `code_library.condition_zone` and never in the stored flow. A new
name, a star or the bin leaves it, a changed flow takes the zone of who saves it. A schedule and its
conditions share the schedule's own zone. A flow saved before this column has none and keeps its zones:
Europe/Zurich, UTC for a message, an appointment or a service event. The editor names the zone where it is
not the browser's. The contents a flow chooses count their days (due, upcoming) in the same zone, in a run
and in the preview.

Further event starts of the blocks (folder, Notes, message, appointment and the
authenticated service inbound) are described in [mobile-code-events.md](mobile-code-events.md).
A start by an **external event**, after which Lumen is to act over a remote MCP connection,
does not belong to the blocks but to the AI routines: only they get
background permissions. Contract: [remote-mcp.md](remote-mcp.md), section “External
event as the start of an AI routine”.

Activating requires a successful test of exactly the saved plan and
the entry revision, current source and action rights, and closed open
runs. Saving a changed definition or archiving pauses starts and running
steps, invalidates the test and activates nothing; a run that waits for the
person ends with it, as on Cancel, because a run of an earlier definition
cannot go on. A save that changes only the name, the description or the
project is a new revision of the same flow: the trigger, its test and the
runs stay. A star alone is no new revision.
An explicit start of editing can atomically pause all running
or confirmation-pending runs with
`PATCH /api/code-library/:id/block-trigger` and
`{revision,trigger_revision,enabled:false,pause_runs:true}`. Model tasks are not
cancelled silently in the process. Normal deactivation pauses only automatic runs.

The trigger API uses separate entry and trigger revisions. `block_trigger_enabled`
in the collection and detail is `null` for manual or old entries, otherwise the current
active/paused state; the status of the last pass stays separate. The run display
returns the five newest results **and all open runs**, so that older work
stays reachable and can be completed explicitly.

Limits: 60 blocks, three nested control levels and 20 non-empty lines
per repeat. What one step hands to the next has no length of its own; a model that
cannot take it says so at its step.
At most 1,000 actual block executions per run stay stored, including
retries; there is no additional limit of 20 AI steps. Waiting is
limited to 3,600 seconds per step and stores the deadline without sleeping in
a worker or SQL lock. Ten runs may be open per account, one automatic run per automation.
An automatic AI step uses the account's AI budget: the tokens (amount of text consumed, including text read
from the cache) that automatically started model tasks consumed in the last 24 hours. The default is
480 million tokens, which is 96 runs of 5 million tokens, the limit for one run (operator:
`LUMEN_AUTOMATIC_MODEL_TOKENS`, upper limit `LUMEN_AUTOMATIC_MODEL_TOKENS_MAX`, as shipped 512 such runs). A
run counts what it consumed, at least 20,000 tokens (one step with tools); a run that has not ended yet
holds back 5 million tokens until it ends, so that runs started at the same time do not overdraw the budget together.
Text read again from the cache counts only a tenth towards the limit for one run, but in full towards the budget:
a run can therefore count more than 5 million tokens, and runs started at the same time can overdraw the budget by
this part. A run only starts while some budget is free; the last one may run to its end. Manual tasks, simple
reminders and model-free routine reports consume nothing.
Text, notifications and other steps without a model keep running even when the
budget is exhausted, as long as they need no AI result that is still outstanding. The account limit
is under Routines → AI budget. If a chain of internal
changes reaches the workflow that triggered it again, Lumen pauses that workflow. With
six independent event starts in five minutes, only the trigger concerned waits. AI tasks keep using the existing account queue.

The dispatcher processes limited, fair batches. It skips entries and runs that are already
locked instead of stopping other runs behind them. Errors are
stored under the held locks; error handling needed outside them
is additionally bound to the observed revision. A late error report
therefore does not overwrite a newly activated or resumed state.

## Conversation tools and paired MCP clients

Discovery happens with **`lumen_code_list`** in the conversation or
**`lumen_server_code_list`** on the paired MCP. Their additive `capabilities` response
contains, even with an empty collection, the shared catalogue, fields usable in conditions,
operators, the current context reference schema, valid source config examples,
block configurations and limits. `condition_fields_by_source` names
runtime fields, not allowed source config keys. A source config example
is serialised for `manual.config` as a JSON string.

Reading, saving a draft, starting test/live, pause/resume/cancel and
activating/deactivating call the same API handlers. Creating a draft uses
an account-bound stable request ID; editing requires CAS, and a changed definition pauses.
Conversation tools return immediately after a start and are meant to end their parent
task, so that a waiting AI child can run afterwards. Earlier
tool responses stay bound to current access. Only your own recorded
CAS successors can replace earlier plan read states of the same task; changes by others
do not allow this, and original records are not rewritten.

Paired clients need Tasks and the note/file/project/
notification rights actually concerned. Runs and activations keep the ID of the triggering device,
so that a later revocation takes effect before further steps. This extension does not
enable a mobile write editor; there, unknown tools and paths stay blocked.

## Describing and taking over as a draft

The proposal path uses the shared v3 catalogue with a valid format example.
`GET /api/code-library/:entry/block-proposal/:task?revision=N` returns directly a
checked `{version:3,nodes}` plan, not a wrapper. Task namespace, owner,
completion and original entry revision must match. Sources and project targets
are not taken over even from structurally valid model answers; the user
chooses them again explicitly. Reading saves or starts nothing.

Invalid answers remain errors and replace no draft. V2 proposals
still get only their previous catalogue and keep their
existing takeover path. The unused server-side `LATER` list was removed after a
caller census; it no longer describes implemented v3 capabilities as
future functions and claims no live message or appointment connection.
