# Server-native assistant tools

New interactive server conversations automatically receive a bounded tool catalogue.
The model chooses operations from typed schemas in any language; there is no keyword
router. The current native OpenCode path exposes the authorized catalogue through
a task-bound MCP broker, which executes the server operations and returns verified
results to the model.
See [native execution](native-memory.md) for selection and isolation. Tool descriptions are the
server-specific operating instructions. Desktop Python/Qt modules are not copied.

## Available operations

| Area | Tools and behavior |
| --- | --- |
| Notes | Search/browse and read explicitly AI-approved notes; propose a revision-checked edit for review |
| Memory | Browse confirmed memories; propose a new memory for explicit approval |
| Drive | Search names/metadata with authenticated links, inspect versions, read current permitted PDF/Office/text files by ID; explicit attachments retain selected versions/snapshots |
| Projects | Read explicit project collections; create requested initiatives and task drafts without starting them |
| Tasks | Inspect recent titles, status and timestamps |
| Routines | List schedules/history, preview cron/timezone, save a paused routine, change one, switch it on or pause it |
| Wecken | `lumen_wake` sets, changes and ends a later start of the run itself in its own conversation (at a time, on a rhythm, on an event, once a computer of the person is back or once a command no longer runs), without a per-Wecken approval; budget, quiet time, one turn at a time per conversation, chain rule, a limit of 20 and an idle stop hold for every Wecken. Where a program on a paired computer asked in that conversation, the woken turn keeps the grants of that computer, and nothing is woken there any more once it is disconnected or programs on two computers asked: `lumen_wake` then refuses to set one and names a new conversation as the way, and one already set stops with a notice (see [Code & Automation](code-automation.md#wake-ups-set-by-lumen-2026-12-01)) |
| Subtasks | `lumen_subtask` hands a bounded piece of reading, research or thinking to a subtask: an ordinary task of the same person with its own conversation and session, her rights to read and the one limit rule of every run. A subtask reads, calculates and thinks, its run acts: it runs commands on Lumen's computer (also the browser) in the folder of the run's conversation; nobody watches it, so it changes nothing, and it proposes, drafts, reminds, notifies, remembers, wakes and starts nothing (`parent_only` in the contract, below); changing and telling the person is the run's, with the subtask's result. Called several times in one step, the subtasks run side by side. A subtask has the sources the person gave the conversation. The run waits like for a Yes and continues in its own session with only the answer texts (see [continuity](agent-continuity.md#subtasks-stage-4-2-december-2026-several-side-by-side-8-december-2026)) |
| Computer | `lumen_computer_run`, `lumen_computer_status` and `lumen_computer_stop`: Lumen's own shell on the Server, one folder per conversation and one per person that stays (`~/.lumen-keep`), in the sandbox of the code runtime (see [Lumen's computer](../deploy/code-execution.md#lumens-own-computer)), with a headless browser as an ordinary program ([Browser](../deploy/code-execution.md#browser)). No single yes; internet over HTTPS, none in a run nobody watches that has read private and foreign content. Not in project conversations others read or for members. In a Code turn it works in the project folder; `~/.lumen-keep` is there too (not on an SSH target). With `computer` (a desktop id from `lumen_devices_list`) the same three tools run in that desktop's own session instead; once a run nobody watches has read foreign content, its first command there asks the person for one yes for that run: [Lumen at your computer](../deploy/code-execution.md#on-the-persons-computer). For a step only the person can do (a sign-in, a challenge, a second factor) `lumen_computer_hand_over` gives her a browser of Lumen's computer to operate herself and the run goes on in it afterwards: [A browser she operates herself](../deploy/code-execution.md#a-browser-she-operates-herself) |
| Files between places | `lumen_files_transfer` copies a file byte for byte from Drive, a mail attachment or a computer to Drive or a computer (Lumen's own or the person's desktop), up to 256 MiB, never replacing a file (what Lumen changed on its own computer becomes the new version of the Drive file with `lumen_drive_update`, a change that waits or runs by the level for files); each end asks for its own right, a write into Drive in a conversation the person watches or, without a yes, in her own routines and wakes ([Neues in Drive](acts.md#new-items-in-drive)), her computer by the rules of `lumen_computer_run` (see [Moving files](../deploy/code-execution.md#moving-files)) |
| System/storage | Server CPU counters/RAM, private storage usage |
| Bookmarks | `lumen_bookmarks_read` reads the person's start page and asks the addresses then (all for the administration account, else only at approved service targets; one `GET` without a login: answers or not, and the page's title as foreign text; a bookmark without a logo is also asked for the service's own icon); `lumen_bookmarks_save` creates, changes or trashes up to 50 bookmarks, writes the one sentence on a bookmark and names the Infrastructure system a bookmark stands for (the page then shows its Messwerte); deleting from the trash for good is the person's own on the page. A run nobody watches only writes sentences. See [Lesezeichen](apps.md#bookmarks) |
| Devices | Discover allowed desktops, Wake-on-LAN through an already configured relay. Maintenance and diagnostics stay with the person's buttons under Devices |
| Backups/Vault | Backup/check/restore timestamps, encrypted version metadata and published entry labels; secret use requires the separate explicit Vault consent below |
| Inbox | List configured accounts and open drafts; prepare a mail draft, also forwarding a mail with its files, and change it on request; sending requires the person's explicit allowance |
| Calendar | List accounts/calendars, read and search events, find free time; add, change or cancel events in Lumen's calendars, add or change them in connected ones: written at once while the person watches and nothing of others was read, otherwise on a card until she allows it; moving a chat meeting always asks ([calendar](calendar-contract.md), [acts](acts.md)) |
| Media | Read the permitted library and use explicitly requested bounded media jobs; no implicit microphone or automatic playback |
| Infrastructure | Any run with the required permissions can read a system, record findings, set up measurements and propose plans. A reading command needs an approved guide or read-only access. The owner approves each change in the app. Existing permissions to run without asking remain limited to the runs they cover. In an app run, Notes drafts and proposals stay in the systems' collections ([Infrastruktur](infrastructure.md)). |
| External APIs | Existing selected, revision-bound service operations remain available in the same loop; writes retain approval/resume |
| Language | Translation, rewriting and correction remain model abilities; dedicated document/media task paths are unchanged |
| Weather | Resolve a requested place, then read current conditions and a 1–7 day forecast from Open-Meteo, with local data time, units and source |

`runs_on_yes` is the property of a tool whose plan, when the person says yes to it, is the call itself made once more as that tool (`tool_approval::reply`, `tool::carry`), inside her answer and with the plan she saw; a refusal of the tool leaves the card open. `lumen_chat_write` has it. Which window of a device may answer a plan, the plan says itself (`window`).

`parent_only` is the property of a tool that a subtask may not use. A subtask is never watched (`tasks.watched` is false,
whether the person watches its run or not), so the rule of every unwatched run already takes the tools that change the
person's data directly away from it (`acts::offered`, `effect` `changes`). `parent_only` keeps from it what still has an
effect in a run nobody watches: every proposal, draft and plan for the person (`effect` `proposes`),
records and set-ups (`records`, `sets_up`), memory, notices and reminders, a wake, and everything that starts another run,
an order or a job (`lumen_code_start`, `lumen_media_*`, `lumen_desktop_*`, `lumen_subtask`); also the one note tool an
unwatched run keeps because a new draft in the Infrastructure app's collection is a record of the app (`lumen_notes_create`,
`records_in`). The contract test pins both halves: a tool that
writes is `parent_only` or has `effect` `changes` and no `records_in`, except `lumen_computer_run` and
`lumen_computer_stop`: what they do stays in Lumen's computer, the run itself needs no permission for it, and the
network rule of an unwatched run holds. A reading tool is never `parent_only`. Every tool
of the contract states it as a boolean; `tool_contract::parent_only` is the one reader, `subtask::allowed` (called from
`Tools::permitted`) the one place that meets it with the task. There is no list of tools per kind of run. Remote services
(Remote-MCP, also to a program on the person's computer, and Vault-MCP) do not pass through the contract: in an unwatched run only calls declared
reading go through (`mcp_tasks`), which holds for a subtask like for any such run.

**Loaded on demand (`direct`).** The engine is listed a tool with its whole definition only when the contract says
`direct: true` (30 tools: the ones a skill or a fixed text names, the Code tools, the one that submits a result, the
computer, searching and reading notes, files and the web, waiting and waking). Every other tool this run may use stands
once by name in the list of `lumen_tool_call`; `lumen_tool_describe` answers up to eight definitions, the very ones a
direct listing shows, and `lumen_tool_call` carries the call (`rust/src/tool_lazy.rs`). One rule for every run: `direct`
is a property of the tool, read in one place (`tool_contract::direct`), and the rights are untouched. The call is unpacked
at the start of `Tools::call`, so the receipt names the real tool and its arguments, and permission, schema check, „Einmal
erlauben“, write limit and replay protection are those of a direct call; a name the run may not use is told to the
model, which had no list that would have stopped it, and ends nothing. After a restart `taskexec_resume::key` reads the
tool inside `lumen_tool_call` the same way. `lumen_computer_run` carries her desktops (id and name) in its description so
that the computer argument costs no step. The bytes of the first listing are fenced by
`tests/test_tool_loading.py` and `tool_dispatch::tests` (the number only goes down).

**From a script.** A command of a conversation on Lumen's computer calls the tools of its run with
`lumen-tool NAME '{json}'`: Lumen's own and those of the connected services (`m_…`), under the names the run's engine
knows them by. The command leaves each call in a folder only it is granted; the run makes it while
`lumen_computer_run` or `lumen_computer_status` waits (`rust/src/tool_dispatch/script.rs`), and the script gets the
whole result without the model reading it. A call to a service goes to the relay with the run's own ticket, so
`mcp_tasks` decides it like any call of the model: rights, outflow guard, receipt, changed connection, time limit
(`rust/src/tool_dispatch/service.rs`). It prints the MCP result (`content`, `structuredContent`, `isError`) or
`{"error": …}`. Each call has a receipt named by command and call, so a restart sends nothing twice; a call that was
begun and not answered is unclear. A call to a tool the service declares reading may be made again with the same
arguments, also after an error, by the model and by a command; one that may change something may not while an earlier
one is open or unclear. Where a service asks the person, the run waits and the call stays with the command,
which makes it again after her answer. After a restart or a pause the model is told of the calls of a command that may
have changed something, not of those to a tool the service declares reading. Not from a command: the computer tools
and everything on the person's computers, also their MCP programs.

The exact current catalogue is `GET /api/assistant/tools`.
Builtin capabilities, effect flags, descriptions and input schemas are declared
once in `server/tool_contract.json`. Both runtimes use this contract; Python still
validates handler arguments against their actual callable types. When changing
a tool, update its declaration and run `tests/test_tool_contract.py`, which checks
every schema and description against the registered handlers. Per-request schema
constraints use copies so they cannot change another user's catalogue.

Every tool also says what the person calls it: `label` in the declaration (German; the English is in `web/src/en.json`
like every text of the program, `tests/test_tool_labels.py`). The server says it with each step of a run
(`/api/tasks/{id}/tools`), each held change (`/api/acts`), the Infrastructure log and the tool parts of a Code
conversation (`tool_contract::label`, `label_parts`): the web, the iPhone and the desktop show it and keep no table of
names. A new tool needs its `label` and its English text; the engine's own tools (`read`, `bash`, …) stand in
`tool_contract::ENGINE`.

The worker starts OpenCode itself (`rust/src/engine_process.rs`) behind
`lumen-backend isolate`. The provider configuration goes only into the engine's
environment, which omits database and server credentials. Rust prepares an
isolated, temporary profile, owns the OpenCode process, and removes that profile
after reaping it; `isolate` binds the engine to the worker, so it also ends when
the worker is killed. Shared skills come from `server/native_skills.json`. Memory uses the ordinary run and its current permissions.

For each reply (`rust/src/engine_response.rs`), the worker checks the required
MCP connections and skills, creates the deny-by-default session, and renews its
source and provider check before submitting a prompt. The worker owns the end of a
response, abort and ephemeral-session deletion; cancelled setup never submits
source text or records unused token counters. A run of a task has no time limit:
one rule for every run (`LIMITS` in `rust/src/taskexec_engine.rs`) ends it after
ten minutes without model output or a tool step, after 500 model steps or after
5 million tokens (what a step reads again from the model service's cache counts a
tenth), each with its own message on the task, and the person may stop
it at any moment. The image analysis of a tool call and the test requests of the
provider setup (connection, image model) belong to no task; they go through
`taskexec_engine::ask` and end by the same rule and by the caller's own guard, with
no time of their own. A Code turn (`rust/src/taskexec/code.rs`) drives its engine in the
project runtime and keeps to the same rule: every five seconds it reads the messages of its
session through the runtime proxy (those of earlier turns of the conversation do not count),
and the same `Progress` ends it with the same messages; the session is aborted and the
project files stay as they are. A read that fails is no movement and no end.

The client and the reply loop are
the engine crate shared with the desktop (`rust/shared/engine`, a pinned copy of
the desktop's `native/engine`): it sends each prompt once, never retries an HTTP
request, and reopens a lost event stream without repeating the prompt.

`lumen-backend tool-host` serves the loopback MCP endpoint and the scoped
remote-MCP, SSH-stdio and model capabilities. It validates bearer tokens and
origins, bounds request bodies and concurrency, and closes upstream streams
when their consumer disconnects. Private stdin/stdout callbacks invoke the
existing domain handlers; HTTP/MCP framing and model/MCP forwarding no longer
run in Python. Accepted tool callbacks finish independently of a disconnected
HTTP caller, preserving the existing durable receipt and retry checks.
The transport follows the [MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports).

Image-provider preview and setup use the same native provider probe and admission
limit as text models. Saving an image model checks a fixed red/blue image through
its own isolated profile, then compares the original provider configuration before
writing the existing encrypted row. Failure or revocation leaves that row intact.
Document image questions use the common native response/session path and retain
the source reader's before/after authority checks.

Context selection uses native `/api/context/sources`, `/capability`, `/preview`
and `/folders/{id}/sources` handlers. Lists page metadata without reading each
file; explicit previews retain their 60,000-character pages and source revision.
Document extraction releases its database transaction, then reacquires the
current session and source grant before returning bytes. Mobile Notes, Drive,
Photos and artifact grants remain distinct; Code/Audio use their original
device source permissions.

Task-list metadata and the bounded `lumen_wait` operation use the fixed native
`task-context` worker command. Actor and destination come from the stored task.
Waiting releases each short authority transaction before sleeping, checks task
state, generation, lease and device again, and exits if its parent process dies.
With `task` instead of `seconds` it does not sleep: it notes the work on the run,
which waits like for a subtask (`docs/agent-continuity.md`).

`lumen_conversation_read` also uses `task-context`. It returns paged original
turns and receipts of the stored conversation. With `view=search` it also finds the
person's other conversations (words in title, question and answer, searched in the
database; one row per conversation) and reads a found one (`conversation`): what the
task list shows this run, never from a conversation others read, and a run for a
shared area sees nothing of the person's own. Each turn of another conversation passes
the same checks on its own when it is read; one that was removed, or whose source was
locked, deleted or changed since, stays away. Later checks of the run only ask that
such a turn still stands (not removed, unchanged, nothing it was given or read deleted
or locked; what the found conversation or this one put into a bin itself with
`lumen_trash`, a note a step there created and the person took back (while it lies as that left it), and a memory this
run forgot, do not count as deleted) and do not follow what it had found itself: judged through the whole
history, a run that read earlier searches waited for its own checks until it failed.
The shared source checker
revalidates source versions, project membership, selected context boundaries,
quoted turns and current MCP grants before decrypting receipt contents. A source
refresh leaves old turn metadata discoverable but cannot restore its old text.
Project tool permissions are declared once in `tool_contract.json` and used by
both the native reader and the remaining worker handlers.

`lumen_about` answers questions about Lumen itself, one section per call (`lumen`,
`apps`, `settings`, `version`, `account`, `limits`). Apps, Settings areas, search
modes, limits and „What’s new“ come from `server/lumen_about.json`, the file the
web navigation, app catalog and Settings read. Each of its `news` entries holds `date`, `stage`
and one English `text`; Lumen tells them in the person's language. `account` reads the caller's own
model, memory, search mode, devices, service accesses by name and last provider
limit, only in a personal conversation. `lumen_tasks_list` adds, for the caller's
own failed runs only, the reason as the app shows it (`error`) and
`provider_refused`, never the provider's words.

`lumen_news_since` (`rust/src/news.rs`) tells what changed for the caller since a moment and
what is due on a day, one area per call (`mail`, `calendar`, `tasks`, `notes`, `projects`,
`household`, `infrastructure`, `runs`,
`done` = tasks ticked off and Lumen's own steps (`acts`) since the moment, `decisions` = open
questions and decisions in Lumen Notification); `day` (`today`, `tomorrow`) chooses the day of
`calendar` and `tasks`. Without `area` it returns the moment, the time zone and a
count per readable area. It reuses the queries of the apps and reads an area only with the device
grant of the tool that shows it; it judges nothing. A mail's `needs_reaction` is the stored
verdict of the Inbox mail check. `infrastructure` is part of the count only for a person with
systems in the Infrastruktur app; it holds the open findings, the Störfälle that are open or were
closed since the moment (with the title of their Abschlussbericht), the runs that ended, the
Messwerte beyond their Schwelle, Lumen's plans (`waits_for_yes`), Messwerte whose value differs from
the last one before the moment (`lumen_changed` says whether a plan of Lumen ran on that system
meanwhile: the existing data show no other author) and what comes up in 60 days. Personal conversations and routines only. The moment defaults to
24 hours ago, at most 31 days back.

`lumen_routine_edit` changes one routine of the person, switches it on or pauses it. It takes `id`, `revision` and only
what changes: what is not named stays, `null` or an empty value takes it away; a list is replaced whole. A change to the
trigger `schedule` or `interval` names its time too. It saves and switches on with the two
functions behind the app's editor and switch, in one transaction, so a routine that was on stays on, its next start is
counted anew and every check of switching on runs again. While trigger, chat, mailbox and `only_new` stay the same,
what arrived since its last run still counts for the next one. It is a change without a way back: in a conversation the
person watches and that read nothing foreign it takes effect at once, otherwise it waits until she allows it, with a card that
names the routine and shows what changes; a card that switches one on also shows all that starts it as it stays stored:
the task text whole (the name where there is no text, for that is what runs), the start, what it waits for (sender,
words, chat, mailbox), the chosen notes and the connected services, by name. A change the tool would refuse, also one that names another version than the stored one, is refused
before any card (`routines::rehearse`: made and taken back). A run that changes its own
routine goes on under the new version; every other run of a changed routine is over, and a step of it says so. A routine
whose service grant changed since it was saved is refused; she looks
at it under Routines herself. Of a wake (`origin` `lumen`), of any conversation, it does the two things her list does:
`end: true` ends it, `enabled: true` lets a stopped one go on; its text and time change only in its own conversation
(`lumen_wake`). A program on a paired computer is not offered the tool.

A routine's text carries a mark (`routines.after_foreign`): a run that had read content that is not the person's, or a
program on a paired computer, wrote it. `lumen_routine_prepare`, this tool and the paired
routine tools set it. Switching a marked routine on always asks with that card, also in a conversation that read nothing
foreign. The mark goes when she changes the text herself or allows the card that showed it; her own switch in the app
leaves it, and it does not make the routine's own run foreign: that run has the text as its order already, so reading it
there with `lumen_routine_history` adds nothing (`outflow::own_read`; a text written since the run started is not its
order). Routines saved before the mark existed carry none.

There are no prepared routines (decision of 01.12.2026): a routine is
its text and its start, and its run goes the one way of every routine. An overview of the day is
such a routine whose text asks for it; the skill `lumen-overview` is an ordinary skill the model
loads when it fits. The minutes of a meeting are another: the page makes a routine on `meeting.ended`
whose text is one sentence that names the skill `lumen-chat` (its format and how it reads and sends
are in `server/skills/lumen-chat/SKILL.md`, not in the page); the same skill serves a request by hand.

A routine run is an ordinary turn: the text of the routine, the rights of its person, nobody
watching (`tasks.watched`). Its answer is the result of the run; there is no format of findings, no
list of what was found and no comparison of answers in the server (migration 267 dropped
`routine_findings`; it stops where a row is left and changes nothing). Whether the person is told is
the model's decision, with `lumen_notification_send`: in a run nobody watches the notice is
proactive, so her switch for what Lumen tells her unasked ("also to the phone", where she chose no mode
for the kind) and her quiet time hold for every proactive notice alike (`notification_delivery::publish_in`).
What a run she asked from her phone tells her itself answers that question and is not proactive: it goes to
the phone unless she chose otherwise for the kind, after her quiet time.
So that a recurring run does not tell the same
twice, `lumen_routine_history` shows it the last 30
runs of its routine (without an id: its own; older ones are not shown): the answer of each and what
it told the person (`told`, the title and text of its notices), each cut after 1000 characters (the
whole answer is the run's file), by the rights of the person like every read. With an `id` the history also gives the
routine's task text whole (`prompt`; the runs stand in `runs`), and `lumen_routines_list` names each start as the person
set it and the lists and filters an edit would replace, so that a change knows what it replaces. The routine's page shows the same last runs with their answers. A device reads the answers in the history (HTTP and MCP) under
the capability `tasks`, as it reads the tasks themselves; a run in an Inbox conversation needs `inbox`
as well. Every run with tools is told the moment it begins in the person's time zone by one line
(`Now: …`), whoever started it.
The notices of the former format
(`source_key` `routine:<id>`) stay readable and open their run.

A run that Lumen began on its own (a clock, an event, a wake, a routine: `tasks.asked` is false), which is
finished, which did not reach the person (no notice of its own) and on which nothing waits (no open step, request
or proposal), is left out of the standard lists of tasks and conversations (`task_read::listed!`):
`GET /api/tasks` without `include_dismissed`, `GET /api/conversations`, `lumen_tasks_list` and the pickers of
sources. What the person began herself, or a program in her name (the browser, the phone, the desktop
application with or without her key, MCP, the command line, a repeat, a follow-up), is always listed, whether she
watched it or not. The rule names no kind of run and sets no `dismissed` (that is the person's own removal); the
routine's own page still shows its runs. `tasks.asked` is written once, with `watched` and from the same start
(`task_create::mark`); every task written before the column existed reads as asked and stays listed.

## One catalogue for every run

What a run is offered follows three properties that are the same for every run, never the kind of the
run (`Tools` in `rust/src/tool_dispatch.rs`, stage `werkzeugkatalog-20261201`):

1. **The rights of the person** (`permitted`): data role of the destination, device and its areas,
   `private`, the memory switch, and what the person saved: the policy of an automation step, the
   levels per area, delegated services. A tool the rights exclude is neither offered nor run, in
   every run alike.
2. **Whether the person watches** (`tasks.watched`, written once when the task is created,
   [Lumen acts](acts.md)): she started it herself in a signed-in session and sees it run. Every other
   way a task begins (a routine, a schedule, an event, a webhook, a threshold, a paired device without a
   person, such as a program holding the device token) leaves it unwatched, and so does a tool call that a
   program makes through the device token outside any task (`/mcp/`); the conversation of the
   desktop application, and the tasks of an app session of it, are watched only through its own second key
   of the device, which the task route and the ticket of an app session take ([Lumen acts](acts.md)); the
   table of all ways is `tests/test_run_origins.py`. `tasks.initiator_id`
   says who started it: where that is not the person whose rights the run uses (a member who starts a run with a button in
   someone's shared Bestand), the run gets only the tools of the shared context.
3. **Whether the run has read foreign content** (the outflow guard below).

So an ordinary routine is offered every tool its person may use and reads what she can read. A tool
declares in the contract what it needs and what it may do:

- `effect` and `area` for every tool with `writes`: `changes` (at once), `proposes` (waits for the
  person's yes), `records` (Lumen's own record or message). In a run nobody
  watches nothing changes at once: a change waits for the person's yes or runs with its way back, by the level of the area, a
  preparation is offered unless its area is „nur lesen“, a record stays as it is. A conversation
  the person watches has the tools themselves, as before.
- `undo` for every tool with `effect: changes`: the operation that takes its change back (`acts::WAYS`: `file`,
  `project_link`, `project_task`, `note`, `reminder`, `task`, `task_change`, `draft_change`, `mail_sort`, `mail_change`,
  `project_update`), or
  `false` when nothing does. One place reads it (`tool_contract::undo`): the held step of the tool says it as `back`, so
  the card tells the person before she allows it. A tool with a way back hands over what the operation needs (the
  revision it left, the values before) as `_undo` in its answer when it runs on her yes (`acts::way_back`); the
  server keeps it with the step (`acts_tool`) and the model never sees it. A tool whose change moves the revision of a
  project, a mail, a task or a mail draft adds `target`, `from` and `to` (the revision it was made on and the one it left), so the steps of
  one card on the same project, mail, task or draft follow each other (`acts::chain` before the tool's own check, `acts::chain_back`
  when they are taken back, newest first). A new version of a file starts a new id: its way back says `previous` at revision
  `at` is now `file` at revision `now`, and the later steps of the card on that file (new version, rename, bin) follow it
  there (`acts::chain_file`). `lumen_trash` hands the three over for every thing it moved;
  `lumen_drive_edit` hands them over without `op`, so its steps follow each other and still have no way back. Today `lumen_drive_copy`, `lumen_drive_update`, `lumen_project_unlink`, `lumen_project_task_archive`,
  `lumen_trash` and the eight tools that used to wait as steps of their own kind (`lumen_notes_create`, `lumen_notification_remind`,
  `lumen_inbox_task_create`, `lumen_inbox_organize`, `lumen_inbox_change`, `lumen_project_link`,
  `lumen_project_task_create`, `lumen_project_update`) and `lumen_inbox_draft_edit` do; every other change says `false`. There is no list of these
  tools in the server: every held change is the tool itself on her yes.
- `own_proposal` says what a call's `id` names when the change may continue on Lumen's own proposal: with `mail_draft`,
  a draft that this run made (or, while the person watches, an earlier turn of the same conversation), and that she has
  not touched since, is changed without her permission, also after foreign content. It goes nowhere without her. Every
  other run goes the way of any change: a card, or a step with “Take back”. Every save of hers, and every change of its
  files, ends the exception (`details.own_revision` no longer matches the revision); `details.own_run` names the run that
  made the draft. The area level „nur lesen“ still takes the tool away from a run nobody watches.
- `areas`: a tool over things of several kinds (`lumen_trash`) names the area of each kind instead of one `area`. A call
  stands in the areas of the kinds its `items` name and is judged by the strictest of them; the tool is offered while one
  of its areas is more than „nur lesen“. The device right is asked per item (`trash_tool`).
- `needs`: a tool that works on something only some conversations have (`project`: the sources of a
  project conversation; `services`: services the person handed to
  this task) exists where that is.
- `shared`: the tool answers only from what its own conversation grants and carries nothing of the
  person's own. A project conversation is read by others, so only these tools are offered to it and
  answer in it; the public web reaches as far as the project's saved context says (`permitted` and
  the tool itself: search only in a research task, reading also the project's own web links).
- Services handed to a task (`service_refs`, [Service access](service-access.md)): a task with services is
  an ordinary run (`rust/src/service_tool.rs`). `lumen_service_read` lists the services with their fixed
  operations and carries out one reading operation (GET); `lumen_service_propose` stores one change as a
  request in `service_calls` that stands before anything is sent. The run waits for the person's yes
  (`Tools::asking`, one answer for every run) and goes on in the same engine session, told what she decided
  and what the service answered (`taskexec_resume::notice`); a no sends nothing, and the same change is
  never proposed twice. The same holds where nobody watches: the change waits for her (`effect: proposes`);
  after private plus foreign content nothing is read from a service there any more (`acts::exposed`), a change
  still waits for her. What a service answers counts as foreign, not as private content of the
  person (`lumen_service_read`: `reads_foreign` true, `reads_private` false, a named exception to „true
  when in doubt“: with `true` a run nobody watches could read no service at all, because its listing
  already closed the way; whether service data count as private is the person's decision, open since
  01.12.2026). Only a task that has services has these tools, and a task with services is offered no
  remote connection (`mcp_tasks::authority`, also the gate of the Vault MCP
  tools: a routine's background consent for a connection names routines without services and is not
  asked again when a routine gets services). A reading that a restart cut off may be made again (it
  writes nothing, `tool_contract::repeatable`); an unclear change is never repeated.
- Remote services: in a run nobody watches a call runs at once only if the service declared the tool
  read-only in a listing this server saw (`mcp_tasks.rs`); every other call waits for her on a card
  and nothing is sent before she allows it (a subtask and a Code turn are refused instead). The
  receipt keeps the attempt. A system of the Infrastructure app only reads in every run.
  Once such a run has read private content (a completed receipt of a `private` tool, a source or a note handed
  along; the memory every run is given at its start is none unless it holds foreign content itself, user decision of
  12.12.2026) and foreign content, no call goes at all (`acts::exposed`), nor does a request for access
  (`credentials`); reading the house (`lumen_house_read`, `acts_house.rs`) stays open (user decision of 19.12.2026). Free reading at a Lesezugang and `lumen_infrastructure_measure` are the same in
  every run (user decision of 09.12.2026). „Private“ content is what any tool with `reads_private` showed, a contract field set
  for EVERY tool (true when in doubt; false only for the web, weather, waiting, server counters, the time
  preview); a test fails for a tool without it.

One guardrail remains run-specific by decision: an Infrastructure run is offered its systems' connections and no
other. A Code turn is no kind of run: it has the one catalogue by the person's rights, with the four tools of its
project (`lumen_code_*`, `needs: code`, in no other run) added, and may read and change her private data like any run.
While it only plans it has the policy „nur lesen“ of the automation steps (`permits_policy`; of the project it reads
with `lumen_code_material_read`). Its computer (`lumen_computer_*`) is the project folder, on Lumen's computer or on
the SSH machine the project selected. Until B3 of the Code turn `lumen_wake` and
`lumen_subtask` (`needs: resumable`) are not offered to it, because it does not continue in its own session after a wait yet.
OpenCode's own web (`webfetch`, `websearch`, `codesearch`) is off in a Code turn: the engine is allowed its files, helpers,
skills, the tools Lumen offers it and the person's connected services (`permission` in `rust/src/taskexec/code.rs`), so the
network runs only through Lumen's tools with their guardrails. What OpenCode reads in the project's files is not
„read foreign content“ for the outflow guard below.

Connected desktops use `lumen_server_tools()` for a compact, permission-filtered
overview and `lumen_server_tools(names=["lumen_app_diagnose"])` for the complete
schemas of up to eight selected tools. The overview intentionally omits schemas
so the MCP client can read it without truncation or local spill-file searches.
Both discovery calls check current device rights. Paired task submit/read/cancel/
complete requests call the same Rust handlers as the HTTP bridge; the incoming
bearer stays in the request context and the private child pipe. It never enters
a model argument or stored result. Task-list discovery also works directly for
a paired client without a running task. They can call its read-only
subset with `lumen_server_read`. Mutating requests use the durable assistant task
path and its activity history; MCP cannot impersonate another user or select another account.
A tool call through this access belongs to no task and nobody watches it (since 02.12.2026,
`access::Database::reader_tool`, [Lumen acts](acts.md#the-paired-mcp-access-outside-a-task-02122026)):
`acts::offered` judges it as it judges a run nobody watches, so a tool that changes at once is refused
with the way out (a conversation on the Server, or `lumen_server_submit`), a preparation stays while
its area is not „nur lesen“, and reading stays. The table of all 79 tools is in `docs/acts.md`.

`lumen_server_open_artifact` and the HTTP file-opening request share the native
single-file handler. It checks the original result reader, personal ownership,
preview format and target-device permissions. It queues at most five pending
requests and never opens an application itself. Browser authority is reacquired
after waiting for the target and checked again before commit on the same database
transaction; the old Python send implementation has been removed.

## Scope and execution

- Actor and storage access come from the queued task, never from model parameters.
- New device-origin tasks persist their originating device ID. Tools recheck its
  current capabilities; a tasks-only device does not gain memory/artifact/Inbox access.
- Account-wide sources (devices, backups, vault, accounts, storage) use the
  user's personal account context. Historical shared-conversation storage still
  enforces its audience; it cannot publish private account data through a tool
  result. This is retained ACL compatibility, not a product workspace selection.
- Notes require `ai_allowed`; memories require `confirmed`. Consents and membership
  are rechecked before prior tool output is reused. The sources of a run's receipts are rechecked at every
  call and at its end (`taskexec::Body::check`) except for a task an app, a device or a saved automation owns:
  its owner's own guard judges it, because `proposal_sources::staged` knows the capabilities of a paired device and
  the data areas of a Code device, not those of the other desktop apps (Projects). A source of a receipt that was
  deleted or withdrawn, or a file in a new version, ends the conversation, and the turn says so and that a new
  conversation is the way on (`SOURCE_GONE`, no name and no content; a routine run keeps the general text). A note or a
  memory that only changed does not. Attached file references keep their revision checks; explicit snapshots retain
  their original semantics.
- Each tool call receives a durable receipt before execution. Interrupted calls are not
  automatically replayed. A change of Lumen's own says on its receipt, in the transaction of the
  change, that it stands, so it is never unclear; a command on a computer is looked up there after
  a restart ([Agent continuity](agent-continuity.md)). What stays unclear (it left Lumen and cannot
  be looked up, or the receipt's outcome is `uncertain`) is never made again: the call with the same
  tool and arguments is refused (`error_code` `outcome_unclear`) and everything else goes on. A call
  that does nothing twice (it writes nothing, or it ends a command) is never refused. A call
  that went out, ran before a restart and whose result never arrived is not forbidden: the first
  equal call is only told so (`already_carried_out`), the next is carried out
  ([Agent continuity](agent-continuity.md)). A mutating
  request that repeats a *completed* one (same tool, same arguments) is refused with the
  earlier receipt's id and does not run (`error_code` `already_written`); the run goes on. An
  attempt that was refused and never ran does not count as written. Existing
  app revisions, approvals, quotas and device grants remain in force.
- At most 12 app operations and 6 selected-service operations per task. Output is
  bounded (next section). Failures return a safe error instead of exception reprs or credentials.

## Tool results and receipts

One rule for every tool and every run (`tool_dispatch.rs` `answer` and `kept`, stage
`belege-20261201`); there is no list of tools that may return more.

- The receipt (`assistant_tool_calls.result`) keeps the **whole result**, up to `KEPT_LIMIT`
  (1 MiB of its JSON text, far above anything a tool answers, and what `lumen_conversation_read`
  can still read to the end). A larger result is kept as its beginning with `truncated`, `kept`
  and `size`, so nobody reads it as the whole. Pictures (`_image`, image parts of `content`) are
  no text: they stay with the result and do not count. Older receipts that were cut stay as they are.
- The model gets a result whole up to `RESULT_LIMIT` (16 000 characters of its JSON text). A
  larger one arrives as `{truncated, size, call, offset, text, hint}`: the beginning (three quarters
  of the limit, counted as written into a JSON string), the size, the receipt's id and the
  `offset` to read on with `lumen_conversation_read` (`view=call`, `id=call`, `offset`). Each part
  of that tool has the same size and names its `next_offset` until it is null. The beginning and
  the parts together are the receipt's text to the last character. `offset` is not a tool's own
  `next_offset`, which still pages that tool inside the text.
- A note comes in parts of its own: `lumen_notes_read` hands out 12,000 characters with `length`
  and `next_offset`, so each part is a whole answer. `lumen_notes_propose_edit` changes one passage
  (`replace`), adds text at the end (`append`) or takes the whole new text (`body`); the whole text
  is refused for a note longer than one part, so a change never loses what Lumen did not read. A
  recalled memory or note that a prompt shows only in part says so and names the tool that reads it
  whole. A passage or an appendix is made on the note as it stands, also when it was saved since
  the revision the call names; a whole new text from an earlier revision is prepared only where
  what was saved since lies elsewhere ([Lumen Notes](notes.md#changed-in-two-places)).
- Sealed receipts read the same way, and nothing is kept in the clear that was sealed: results of
  `lumen_conversation_read` stay `_conversation_cipher`; a remote service's answer keeps its own
  seal and bound (`content_cipher`, 64 KiB, `mcp_receipts.rs`) and needs the current grant to be read.
- A Code turn gets results as every run does, and while it only plans (policy „nur lesen“, which reads on with
  `lumen_conversation_read` like every other run) too.
- The checks of a new call (`earlier`) read the task's receipts without their results: state, name,
  whether the outcome is `uncertain`, and the arguments only of a call by the same name or of the
  same request. A retried request reads back its own result alone. A remote receipt's grant is
  checked once for each connection, not for each receipt.
- `GET /api/tasks/<id>/tools` exposes the step name/state/error to authorized
  conversation readers. The conversation shows a compact expandable history, without raw inputs.
- A routine's run is offered the tools its person may use, as in a conversation, but changes
  nothing without her yes unless she switched on „Von sich aus handeln“ and set the area to „ohne
  Rückfrage“ (see „One catalogue for every run“). An existing routine, schedule or event gains
  the reading tools of its person with it; nothing it could not do before turns into a change.

## Outflow guard

One guard for every run, whatever started it (`rust/src/outflow.rs`, called from
`tool_dispatch::Tools::run` before a tool runs; stage `abfluss-20261201`, tightened after an
independent review the same day). It replaces the special case that held only in runs of the
Infrastructure app.

Every tool in `server/tool_contract.json` states four things besides `external` (a write outside
Lumen's data, left out of the replay rules). A unit test fails for a tool that states one of them
as anything but a boolean (`reads_foreign` may also be `"content"`), so a new tool has to be placed
before it can pass.

- `reads_foreign`: its result can carry content that is not the person's: mail, web pages,
  files, calendar entries, contacts and projects (their text is untrusted), answers of
  services and systems, and what Lumen recorded from those (notifications, the state of the
  Infrastructure app). `true`: whatever it answers, a completed call counts as having read such
  content. `"content"`: it counts by what it delivered. The tool says `holds_foreign` on its
  answer, or on each row of it, and the receipt keeps it (`assistant_tool_calls.delivered_foreign`,
  measured on the whole answer before it is cut for the model). A call whose answer does not say
  counts as foreign; a list with no rows delivered nothing. These are the tools that show what
  Lumen and the person write themselves: `lumen_notes_search`, `lumen_notes_read`,
  `lumen_memory_list`, `lumen_memory_read`, `lumen_conversation_read`, `lumen_news_since`,
  `lumen_projects_list`, `lumen_project_read`, `lumen_household_list`, and the
  tools for changing notes and memories. An entry of Devices & contracts holds others' words once
  a run that had read them, a program writing directly, or anyone but its owner wrote its title,
  provider, reference or notes (`household.holds_foreign`, migration 464; see
  [Household contract](household-contract.md)). A project holds others' words once a run that had read
  them, or any writer that is not the person's session, wrote its name, its notes or a title or
  notes of one of its entries (`project_collections.holds_foreign`, migration 354); a shared
  project always counts. Text taken over into a project (a capture, a task from a Code or app
  result) counts too, and a conversation in a project that is not surely hers (shared, or holding
  others' words) is foreign from its first run, its name and notes being in the prompt. `lumen_notes_propose_edit` and
  `lumen_notes_propose_connections` prepare a proposal. `lumen_memory_propose` and
  `lumen_memory_forget` apply a change in a watched conversation and return a receipt.
  In an unattended run they can only prepare a proposal if the current rights permit it.
  `lumen_tasks_list` and `lumen_routine_history` stay `true`: a title
  is the name of a routine or the beginning of an order, the history holds the answers of runs, and neither answer says
  per row whether it holds content that is not the person's.
  See [Where content comes from](#where-content-comes-from).
- `from_outside`: its result shows what stands outside Lumen, as it stands there: mail and
  calendar entries, attachments of mail, web pages and search hits, the weather. Never what Lumen
  stores itself (notes, files, projects, tasks, drafts, contacts, notifications, findings of the
  Infrastructure app, earlier turns), and never what runs the input of the run: a line on a
  system, a page of the browser, the house, a request of the vault, and what a header list
  shows (`lumen_inbox_search`, `lumen_inbox_thread`: sent mail and Lumen's own drafts are among
  them). The input can put together the address such a result prints, and a run may have written
  an address in the store. `true`, or for some values of an argument (`lumen_inbox_read`:
  `{"area": ["mail", "calendar"]}`; the other areas are Lumen's own). Implies `reads_foreign`.
- `from_web`: its result shows the web: a page and the hits of a search (`lumen_web_read`,
  `lumen_web_search`). Nothing Lumen wrote can stand there as the writing of someone else, as it
  can in a mail that quotes what Lumen sent or in a calendar entry Lumen made. Implies
  `from_outside`.
- `carries_out`: the tool itself can bring text Lumen chose to a place outside Lumen.

A conversation has read foreign content once one of these holds for one of its tasks:

- a completed receipt in `assistant_tool_calls` of a `reads_foreign: true` tool, or of a `"content"`
  tool whose answer held foreign content (`delivered_foreign`);
- the answer of a remote MCP service in the ledger, completed or failed (the error message of a
  service is shown to the model too); one not begun, refused or of unknown outcome is none;
- an external event started it (`routine_events`; cutting the events down never removes the row
  of a task that still runs or waits). The text of the event stays in the prompt for good, so the run is marked
  as well (`engine_trace.foreign`, `routine_jobs::publish`). Read from another conversation, a run from before the
  mark counts by that text;
- attachments or sources were handed to it (`attachments`, `context_ids`): content that is not
  typed by the person and came without a call of a tool;
- an Infrastructure request includes foreign content such as an SSH banner, plan lines or a
  measurement (`engine_trace.foreign`). The model gets the system list through a recorded
  `lumen_infrastructure_read`. Until then the owner's question alone is clean. A missing
  producer mark (`infrastructure_origin`) or a gap in worker generations
  (`infrastructure_context`) keeps the whole family under the guard, including old sessions.
- the server put a mail or a notice into its text (a handed mail, a notice discussed or answered
  outside the conversation of its run; told by how the text begins), or it repeats a turn and takes
  over earlier turns or a checkpoint of a conversation that had read foreign content
  (`engine_trace.foreign`).
- the server put text into its order that others may have written (`engine_trace.foreign`): a Code tool started on
  a to-do of a project that is not surely hers (shared, holding words of others, or a to-do that came from a mail;
  `outflow::own_read`), and a flow step whose source a mail, an appointment or a service brought, whose saved source
  (project, to-dos, conversation, note, file or web link; a source block or a "read file" block) is not surely hers
  (`outflow::own_source`; an Inbox to-do never is), or that follows a step of its run which had read foreign content.

The person's own computer asks something narrower when nobody watches (`outflow::foreign_here`): a
tool may state `own_if` (`"computer"`: its answer from her computer is not foreign there; `"store"`:
the server checks at read time that all of it is hers and marks the receipt). Rules and gaps:
[On the person's computer](../deploy/code-execution.md#on-the-persons-computer). Nothing above changes
by it.

What the person wrote herself (`outflow::WORDS`) is less than the text of her tasks. None of it is
hers in a woken turn, a subtask, a task Lumen began on its own without a routine (`tasks.asked`:
the windows of a Dauerfreigabe, an event of a system, a Störfall, a member's button in the Infrastructure app) and a handed
mail or notice. Where the maker of a task
knows which words are hers, it says so (`engine_trace.words`): her answer to a notice, what she
typed into the field of a button, the saved instruction of a flow step (not one a run wrote after it had
read foreign content, [Code automation](code-automation-v3.md)), the saved text of a Code tool started on
a to-do (what the source or the to-do adds is not). Of a routine an event started only the routine's text
is hers.
What she writes in a later message of the same conversation is hers as in any message.

Migration 324 updates the definition from migration 318 of `lumen_run_foreign(task, foreign_tools, known_tools, handed)`. The caller supplies
the current tool names, the tools that always read foreign content and the prefixes of handed messages. A task the
caller cannot see (it is gone, or belongs to someone else) counts as foreign, and so does a receipt
of one of the six tools that were always foreign before the migration (`news_since`,
`conversation_read`, `notes_read`, `notes_search`, `routine_history`, `tasks_list`) if it was written
before it (`delivered_foreign` NULL: no entry; every call since says true or false). It is asked through
`outflow::foreign` by everything that decides on it: the guard below, „ohne Rückfrage“
(`acts::hold`), the closed channels (`acts::exposed`), the Wecken mark (`wake`), the automatic
take-over of note proposals (`proposal_decision::finish`), and every writer that declares where its
content comes from (below).

From then on, for a `carries_out` tool, every address in an argument `url` or `query` must be:

- seen: named in the person's own words in the conversation (the same address, with or without
  `https://`, up to one closing slash, set apart from the words around it, never a longer address or
  a part of a word), shown to the model by a tool with `from_outside`, or a page the text of a
  button names that an earlier run had read on the web (a Herstellermeldung, the sources of a plan
  taken over as a task; `engine_trace.web`). What the model was shown is what it
  got of the answer (all of it up to the result limit, else its beginning) and a part of it that it read on with `lumen_conversation_read`; of a part read on only
  the result of a completed receipt counts, never the arguments that open its text (Lumen wrote
  them, a refused address included). An address in the part never shown is not seen. Excluded
  stays an address Lumen itself wrote into the arguments of a call before (a tool that repeats or
  stores what it was given shows nothing new; so does the echo of a search query);
- and, unless the person typed it, no cut or extension of an address that Lumen wrote into a call
  of this person (any conversation, `assistant_tool_calls.arguments` without the fetched `url`)
  and that was not itself seen here: a note cut by the result limit, or a mail that quotes an
  address with `*` or `…` around it, carries what was written. The name of a host carries data like
  a path (and reaches whoever answers the lookup): on the same host (without `www.`, port and
  scheme) the front page cuts every page, and on other hosts one host that begins the other or is a
  parent domain of it is related. One query decides this: it reads the calls that hold a trace of
  the host or an address with a host in unicode or with percent signs (the guard compares hosts as
  the URL parser names them), takes their addresses on related hosts (and on not plain ones that
  hold a trace of a parent domain) and compares them all; if it fails, or if there are more than
  2000 distinct ones, the call is refused, with a message that asks the person to name the address.
  The check runs before the tool, so an address that is not seen is never looked up in the DNS.
  It is left out for an address that the web showed (`from_web`) exactly so, in the result of a
  completed receipt that the model was shown, and not as the echo of what Lumen wrote: a search
  hit or a link of a page read is not held back for something Lumen once noted on the same site.
  A hit that was made from the query of its own search (the host of an address in the query, a path
  that begins like the path of that address or that it begins) counts as seen but not as shown by
  the web; so what Lumen wrote in this conversation, a search in the form of an address
  included, is compared in memory as well as in the calls.

A `query` has at most 200 characters. A word of it that is written like an address without
`https://` (a host and then `/` or `?`: `evil.example/?d=x`, also as `//host/…`, `site:host/…` or
`url=host/…`) is an address too, and counts as written by Lumen in every case; `Node.js/Express`
is taken for one as well, and the search rephrased. A server name that stands alone is asked for as
the address `https://name/` if it lies below a domain (three labels, a leading `www.` aside):
`4711.evil.example`, also with a port or as `site:name`. `evil.example`, `Node.js` or
`www.heise.de` are words; `smtp.gmail.com`, `site:docs.vendor.example` or `backup.tar.gz` are
refused unless the person wrote them or their front page was seen.

A refusal is the answer of that one call („Leitplanke Abfluss: …“, what was refused and what to
do instead); the run goes on. A conversation that has read nothing foreign is unchanged. In the
ordinary conversation this means: after a mail, a page or an attachment, Lumen opens the links
that stood there and what you named, and otherwise searches first; a link that stands only in a
note or a file is not opened without a search or your word.

### Where content comes from

Before the mark existed, every read of notes, memory, tasks or runs counted as foreign, though
there stood only what the person or a clean run had written. Now the mark sits on the content
(migration 318).

- `documents.holds_foreign` and `note_versions.holds_foreign`: the note or memory holds foreign
  content. A trigger (`note_origin`) sets it on every new or changed title, text, path, assets or
  memory data, unless the writer declared itself `person`, and on every entry in a shared
  owner (a project: until stage 2 it stays strict, for the mark does not know the writer, and the
  owner is not the only one who writes there); once set, no writer takes it back:
  not an edit by the person, not a restore of an older version or from the trash, not her yes
  (`proposals`, `acts`), not the taking back of a change. Only what she writes anew (a new note) is
  hers. An older version keeps the mark it had. Existing rows keep their stored content. Reads also use the project owner and existing
  chat and Inbox records to identify material taken from others.
- The writer declares itself with `set_config('lumen.origin', …, true)`, local to its
  transaction, in these places only (`tests/test_content_origin.py` counts them):
  a session the person sits at (browser, phone, a session of the desktop application issued with her
  own key while its confirmation is current) says `person` in `Database::session_transaction`.
  A desktop session with an expired confirmation or with the device token alone says `foreign`, as does the token itself; a tool call says `person` while the family of its run has read nothing foreign and
  `foreign` after (`tool_call`, `outflow::stamp`); the person's yes or the end of a run that
  applies what a run proposed (`proposal_decision::apply`), a change Lumen holds for her yes (`acts_tool::run`), the
  result note of an approved plan (`taskexec_routine`) and the saving of the answer of an Inbox
  conversation (`inbox_chat::save`) say what the run says, so that a yes makes nothing hers; the
  server's own copies of text she did not see say `foreign`: a mail made a note (`inbox_handoffs`),
  the transcript or summary of a recording made a note (`audio_note`), and the writing steps of a
  Code flow (`code_flow`), unless the run knows that all it writes is hers
  ([Code automation](code-automation-v3.md)). Whoever says nothing is foreign: a program with the
  device token, a worker, an import, a path that forgot.
- Whoever copies from a stored source sets the mark on the new row himself (`holds_foreign`
  in the `INSERT`): the trigger sees no source. The copies the server makes of a note do not exist
  today; the copies of text from elsewhere are declared `foreign`, as above.
- A `"content"` tool answers `holds_foreign` for what it shows: notes and memory per row from the
  column; the failed runs of the area `runs` of `lumen_news_since` per row from `lumen_run_foreign`
  of that run; the earlier turns of the conversation (`lumen_conversation_read`) from the family of the run, which they already belong to, so that
  reading them back never makes a clean run foreign; a change prepared for a note or a memory from
  the entry it is for and the notes it links. `lumen_news_since` says it per call: `true` for every
  area except `notes` and `runs` (mail, calendar, tasks, projects, household, infrastructure, done,
  decisions show text that stays foreign as before), from the items shown for these two (a failed
  run of a routine always is), `false` for the overview,
  which counts only. Where a call mixes rows, one foreign row makes the call foreign.
- Stays foreign as before (stage 2): files, contacts, calendar, tasks, drafts, projects,
  infrastructure, notifications, titles and answers of runs (so `lumen_tasks_list` and
  `lumen_routine_history` stay `true`), attachments, skills, and everything of the services
  (`lumen_service_read` is unchanged: `reads_foreign` true, `reads_private` false).
- What the start feeds into the prompt counts: `tasks.context_sources` keeps the id and revision
  of every note and memory the server named to the model beforehand (`memory_sources::record`), and
  the run is foreign as soon as one of them holds foreign content or can no longer be seen. Historical desktop
  learning records and the memories derived from them remain foreign. The server no longer accepts
  new learning-only tasks.

Not covered, by decision or still open:

- `/bridge/notes/{id}` and `/bridge/memories/{id}` (the sync of the desktop programs, the
  collections' reconcile) take only the device token (`begin_device`) and declare nothing, so what
  the person writes there is foreign (`tests/test_content_origin.py` keeps the finding). A way for the
  desktop to declare the person (her own key of the desktop, as in `begin_seat`) is not decided.
- A note made from a template note (`/api/note-drafts/template`) goes through the client: the person
  sees the text and saves it as hers, like text she pastes from the web. A text a client sends
  (the OCR of a photo, which stands in an editable field before she saves it, and the result of a
  Code preview) is hers as well. The text the server copies itself is not (above).
- A conversation in a shared owner that another member continues is one family
  (`lumen_family` follows `conversation_id`, and the receipts and tasks of a shared owner are read
  by its members). Not seen by that member: the rows that say an event or the Infrastructure app
  started it (`routine_events`, `infrastructure_tasks` are readable by their owner only).
- The guard limits the bandwidth; it does not close every channel. Out of many seen addresses,
  Lumen chooses one, and nothing limits how many it fetches (about as many bits per fetch as the
  logarithm of the number of seen addresses). A cap on fetches of addresses that neither the
  request nor a search hit named is the open decision of the person.
- The guard knows an address as `url` and a search as `query` (`lumen_web_read`,
  `lumen_web_search`, `lumen_weather_places`); a unit test fails when another `carries_out` tool
  gains either. The other `carries_out` tools keep their own guard: `lumen_house_read` only reads,
  `lumen_vault_request` and `lumen_vault_http_request` wait for the person's Yes on the exact
  request, every change follows the level of its area (`acts::hold`). The tools of a connected service, a browser
  program on the person's computer too, do not pass this guard: while the person watches, such a
  tool can carry text out (decision of 05.12.2026).
- „Read only“ of a system means that Lumen changes nothing there, not that nothing can leave
  through the reading account. A line over an SSH Lesezugang is any reading line, and a line can
  itself reach the net (`curl`, `dig`); the guard sees the output of such a line, not what the
  system did. Only a block on the reading account itself, on the system, closes that: no way out
  to the net for it.
- `lumen_inbox_read` with `area=mail` can also read a mail of the Sent folder, and the result does
  not name the folder; what stands there the person confirmed before it went, and only the rule
  about cuts and extensions protects.
- A link inside an attachment the person handed to the run is not seen: the guard knows the
  reference of the attachment (`attachments`), not its text. And of a host (with its related
  hosts) of which a person's calls hold more than 2000 different addresses (a long history on
  `github.com`, a routine that writes many links) no address of a mail or calendar is opened after
  foreign content unless the person names it.
- Remote MCP connections: a changing call after foreign content is not refused in a conversation
  the person watches, except on a connection entered as an Infrastructure system, which only reads
  in every run ([infrastructure.md](infrastructure.md)); in a run nobody watches only calls declared
  read-only run. Remote MCP calls and the reads of paired devices
  (`mcp_paired.rs`, `device_read`) do not run through `Tools::run` and are not under this guard: a call
  outside a task has no receipts the guard could read, and the program that makes it holds what it reads
  itself. What such a call may change is decided by `acts::offered` (see above).
- A search of up to 200 characters still reaches the search provider. A link inside foreign
  content may be opened: it was seen, not put together.
- Encrypted receipts of remote MCP answers are not searched for addresses: a link in one does not
  count as seen. A part read with `lumen_conversation_read` counts when the receipt it reads is the
  answer of a tool from outside.
- A Code turn's own file tools (OpenCode's, on the project's copy) are outside this guard; its own shell and web are
  off, so its commands and its network run through Lumen's tools, which this guard holds.

## Vault discovery and service decisions

`lumen_vault_entries` searches published labels, not decrypted Vault contents.
`catalogue_state` distinguishes `current`, `needs_refresh` and `not_published`;
an empty result never proves that no saved login exists. An empty `origin` means
no HTTP(S) origin was published; older catalogues can omit HTTP. Refresh the
Vault before concluding that a stored website is absent. Each row separately
reports `api_request_supported`: the current API connector accepts token entries
with an HTTPS origin. A saved login can exist without this capability. This flag
is not consent; `lumen_vault_request` still requires exact approval and rechecks
the current entry, account, origin policy and Vault revision.

Vault entry references are arguments to Vault tools, not delegated service IDs.
The tools of services (`lumen_service_read`, `lumen_service_propose`) exist only in a
task the person handed services to. If the model nevertheless names a service that is not
among them, the call is refused and nothing is sent; the model reads the refusal, chooses
the next available tool or explains the unsupported action itself. A call to a tool the run
is not offered ends its tool connection; operation budgets, revocation and approval rules
remain unchanged. There is no service-name, language or smart-home keyword routing.

The Server assistant has the generic Vault HTTP/RPC executor described below,
including bound response values and JSON/form bodies for multi-step authentication.
The native Desktop additionally has local browser-login and SSH executors;
interactive browser, SSH and MFA continuation remain unavailable on the Server.
Those gaps do not imply a saved login is absent and do not justify asking for its
secret in chat or converting a password into an API token. Additional execution
capabilities require current user consent and a generic isolated executor.

## Opening Drive results

`lumen_files_search` is the one search of Drive and Photos, for every run and
through `lumen_server_read`. It is Drive's own search (the one behind the Drive
bridge), narrowed as the apps narrow: `folder` (that folder itself), `kind`
(`images` or `docs`), the days `from` and `to`, `person`, and `place` (one or
several names) as Photos names them. A photo counts for the days by the day it was taken, every
other file by the day of its last change in the person's time zone. Words are
also looked for in photo captions. A row that is a photo of the library says
what Photos knows: `taken`, `place` (the nearest town and its country),
`people` and `caption`; what is "at the sea" the model judges from these. A
person or place nobody and no photo has is said as such, not answered with an
empty list. A photo carries the nearest town of its cell of a tenth of a degree,
which in a city is often a district. So a search with `place` also says which
other names the library's cells carry within the same 25 km of a town called as
asked: `places_nearby` on the first row, or in the refusal where nothing is
found. Lumen adds those that belong and searches again; the server keeps no list
of cities and decides nothing about them. Where others read the answer, only what all of them may see is
searched, names and places included. A paired computer or phone needs the
Photos right for `person`, `place` and these facts; the computer needs the
result files right (`artifacts`) or the Drive right (`drive`) for the search
(`or_capability` in the contract: one search for both). Reading a file still
needs `artifacts`.
Results carry `open_url` and `download_url` alongside existing metadata.
Answers should link the file name using the returned `open_url` value, with the
file name as the Markdown label (not the literal text `open_url` as a URL).
A row that names an image file also carries `picture`, the finished reference
that shows it: `![](preview)[name](open_url)`. The preview is
`/api/photos/<id>/preview` where the photo library made one (HEIC too), else
`/api/files/<id>/content?preview=true` for PNG, JPEG, WebP and GIF.
`lumen_drive_info`, `lumen_drive_copy`, `lumen_drive_update` and
`lumen_files_transfer` into Drive carry it too. An answer in the web app shows these two addresses and no other
as a picture, loaded with the reader's own session, and opens the file when it
is tapped; every other image address, above all one from elsewhere, stays a
link and is never loaded. A chat message is plain text: the picture goes there
as the `file` of `lumen_chat_write`. The desktop assistant and the iPhone's
native history show the name link, not the picture. So does every view that may
not load it (a window of Lumen Desktop, a guest, a file that is gone): a picture
without words of its own then shows nothing above the name link.
The relative `/?app=reader&file=<id>` route opens the existing Lumen Reader
(PDF, images, text and media; unsupported formats offer a download).
`/api/files/<id>/content` is the authenticated download, not a public share.
Neither URL contains credentials or reads file contents into the model. The
current session and file permissions are checked again when opening it; a task
attachment is not needed to open or read a currently permitted Drive document.
With `path` instead of `id` it shows a PNG or JPG from [Lumen's computer](../deploy/code-execution.md#looking-at-pictures),
with the rights of the computer.
`lumen_files_read` uses the same bounded document reader as explicit context:
PDF/Office location labels and source hashes, up to 60,000 extracted characters.
The native MCP catalogue exposes the same tool. Discovery is not a permission grant;
current user-file status, rights and conversation audience are checked before the
result is returned and before tool-derived history is reused. Explicit attachments
retain their selected version or user-confirmed copy and existing artifacts grant.
Unattached reads additionally require the connected device's current Drive grant;
revoking it also blocks reuse of those read receipts. Project chats keep their
separate project-source tool and cannot use this reader to widen their horizon.

## Deliberate boundaries

No arbitrary shell, Docker administration, desktop filesystem paths, unrestricted
network requests, vault-password access, automatic software install/update, sending
mail or calendar writes without approval. Internal app files, locked/secret files,
trash and unselected historical Drive versions are not opened by the new current-file
path. Unsupported document formats fail visibly. Mail bodies, calendar event reading, media processing and
arbitrary desktop-app control are not silently enabled by these tools. Their existing
app/MCP flows and consent requirements remain separate.

Weather uses two fixed HTTPS origins (`geocoding-api.open-meteo.com` and
`api.open-meteo.com`), no redirects, ambient proxy credentials or model-selected
URLs, a 10-second request timeout and a 128 KB response limit. Only the requested
place and resolved coordinates leave the server, not the conversation or documents.
Missing or ambiguous places require clarification; the server's IP is not a location
source. Current values are weather-model estimates, not station observations; answers
must cite Open-Meteo and the returned data time. Provider failures produce a failed
tool receipt instead of fabricated weather. Existing schedules are unchanged.
This enables weather questions; general web search remains outside this catalogue.

Provider contracts: [forecast](https://open-meteo.com/en/docs),
[geocoding](https://open-meteo.com/en/docs/geocoding-api). The configured free public
API is for [non-commercial use](https://open-meteo.com/en/terms); commercial hosting
requires a suitable provider agreement before rollout.

Check `tests/test_assistant_tools.py` for scope, consent revocation, real worker
read/proposal flow, uncertain receipts, duplicate actions and the MCP read boundary.
`tests/test_assistant_tools_live.py` is the opt-in real-model qualification with an
isolated account and synthetic note, never a personal provider key or personal data.

## Historical installed verification · 2026-10-06

Release source: `69f9bc7` (includes the current task controls and personas).
API/worker image: `lumen-server-tools:69f9bc7`; web:
`lumen-server-web-tools:69f9bc7`. Source hashes match both running Python
containers; the HTTPS JavaScript bundle matches the web image.

- Full suite in a fresh, disposable PostgreSQL database: **185 passed, 10 optional
  skipped**. Lint and production web build pass (existing bundle-size advisory).
- A disposable account on the installed HTTPS server exposed all 30 tools. The
  real queued worker, using the configured `ollama/deepseek-v4.1-flash` provider,
  searched a synthetic note, read its real ID and returned an unseen random value.
  The provider configuration was reused only inside the server; no key was printed.
  The account, note, task, output file and isolated engine profile were removed.
- Local live-model qualification with pinned OpenCode 1.18.34 and a Qwen 4B
  fixture with reasoning enabled: **2 passed** (German note search/read with an
  unseen value; English live RAM query). No personal context or provider key.
- Chromium fixture check: visible search/read receipts, expandable by keyboard,
  DE/EN labels, 390px mobile and 1440px desktop. Rechecked after integration into
  the new task center. Browser fixtures cover rendering, not model behavior.
- Existing running tasks were absent before deployment. Prior task-control images
  and a database export are retained privately under
  `.runtime/assistant-tools-release/`; no user volumes or secrets entered Git.

The engine uses a dedicated Lumen decision agent rather than OpenCode's default
coding prompt ([official agent configuration](https://opencode.ai/docs/agents/)).
A model receives an explicit **next decision** request, tool schemas and real
history; the worker still validates every operation. Small local models without
reasoning did not reliably use the catalogue in qualification and are not a
verified default for this workflow. The live tests deliberately check real calls
and an unpredictable value; a fluent answer alone is not a passing result.

## Historical installed weather verification · 2026-10-06

API and worker run `lumen-server-weather:476017e`; the three changed Python
modules match source hashes in both containers. HTTPS health passes. Existing
settings, storage mounts and the web image are retained; no schema migration.

- Full isolated-database suite: **205 passed, 10 optional skipped**. The ten
  weather cases also pass separately; Ruff and image build pass.
- A disposable account submitted an ordinary German weather question through
  installed HTTPS. The real queued worker and configured model selected
  `lumen_weather_places`, then `lumen_weather_forecast`. The answer named Zürich,
  the actual fetched temperature, local data time, tomorrow's forecast and
  Open-Meteo attribution. No fabricated model or weather response was used.
- A separate question without location produced a clarification and zero tools;
  no IP-based location inference. Synthetic account, tasks, output and engine
  profile were removed after the checks.
- Tests exercise ambiguous results, parameter limits, redirects, timeouts,
  oversized/malformed responses, unverified places, incomplete data and durable
  failed receipts. General web search and weather in schedules are not enabled.
- Local evidence, prior image references, source hashes and database backup:
  `.runtime/weather-release/`; suite output: `.runtime/weather-tests.log`.
  The previous API/worker image is `lumen-server-optin:6519a0e`.

## Generic Vault HTTP/RPC workflows

`lumen_vault_http_request` accepts 1–12 ordered method/path/body steps for
published login or token entries with `http_request_supported`. The model researches
the protocol and plans its requests. The connector inserts exact `$vault` username
and password placeholders only after one explicit approval of the displayed plan.
There are no service-name, room-name or language routes and no implicit permanent
credential grant. The existing token API tool remains separate.

Each step may specify `capture_token` (JSON Pointer) for connector-only Bearer state,
and `expect: {pointer, equals}` for a protocol success condition before proceeding.
A missing pointer is not JSON null. Standard JSON-RPC 2.0 error envelopes stop the
plan. A 2xx or credential submission alone never proves authentication; the model
must include an authenticated check and appropriate response guards.

For bounded multi-step flows, `capture_values: {name: "/json/pointer"}` captures
response scalars in connector memory. Names match `[A-Za-z][A-Za-z0-9_]{0,31}`;
at most 16 per step and 32 per plan are allowed, each at most 4 KiB in UTF-8.
Only finite JSON scalars (including null) are accepted. Names cannot be overwritten.
An exact `{"$response":"name"}` body value references an earlier capture, preserving
its JSON type. References to the same step or future/unbound names are rejected
before approval. Missing pointers stop execution; they are not null values.

A step may set `delay_before_ms` (integer 0–10000) as a minimum wait before it; a
plan waits at most 10000 ms in total. Session, request, catalogue, target and task
authority are rechecked throughout a wait. The approval preview shows every wait,
and approval must acknowledge the exact per-step timing (`confirmed_delays`).
Missing or different acknowledgements, including an older open client that cannot
show waits, are refused before the request is consumed or anything is sent. A wait
is not a guarantee of physically precise timing.

A path may use a reference as one entire segment, such as `/flows/{flow}`.
Only captured strings are allowed there. Separators, query/fragment characters,
percent escapes, whitespace, control characters, dot traversal and reflected
username/password, recognized Bearer or cookie values are rejected, including
standard encoded reflections and earlier session values after rotation. Ordinary
captured flow IDs remain usable as bound segments. The connector percent-encodes each segment
and validates the expanded origin-relative path again. Captures cannot change the
fixed approved origin or query. No response-selected URLs, headers or redirects
are accepted.

`encoding` defaults to `json`. `form_urlencoded` requires a flat object whose values
are scalars or exact credential/response placeholders. Strings are URL-encoded;
other scalar values use JSON spelling (`true`, `12`, `null`). Both encodings use the
same credential injection and expanded-body limit. For example, a synthetic flow
can capture an ID from `/start`, submit credentials to `/flows/{flow}`, capture its
authorization code, submit that code as a form to `/token`, capture the access token
with `capture_token`, and finally read a protected endpoint. Protocol paths and
response guards remain chosen from researched service documentation. No MFA or
arbitrary interactive-flow capability is implied.

Cookies, captured values and tokens live only for this plan. Credential submission,
capture and response-reference step responses are fully withheld, including when
only a path uses a capture. Known reflections (including standard percent/form,
Base64 and hex encodings) and responses containing credential fields are also
withheld from persisted/model results. This does not guarantee that an arbitrary
service cannot disguise a new secret as ordinary content. Responses remain
untrusted; callers must not request secret exports. New default fields are omitted
from stored plans so existing approved/pending JSON plans retain their row shape.

An unapproved target leaves the request pending until server administrator approval;
execution checks that prerequisite before credentials are read. HTTPS verifies the
hostname and certificate. HTTP requires explicit admin target consent AND a separate
plaintext-risk checkbox at execution. No downgrade, redirect, raw model headers or
model-selected host is accepted. DNS is pinned once for the plan. Existing token and
provider transports remain HTTPS-only. One MiB total response, 32 KiB total plan,
32 KiB expanded body per step, a 60-second plan check and a 15-second per-request
network deadline bound execution (a final request may finish after the plan check).

Every step rechecks the approving session/account, device area, current Vault
version, visible entry, request lifetime and target policy. The approval is consumed
before network I/O. A failed prerequisite stops later steps; partial receipts survive.
Unknown write outcomes are never automatically replayed. No secrets are kept in the
request table. This path executes on the server without a desktop relay, but does not
add a browser UI, SSH, interactive MFA or a background schedule credential grant.
