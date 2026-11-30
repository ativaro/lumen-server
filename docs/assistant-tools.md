# Server-native assistant tools

New interactive server conversations automatically receive a bounded tool catalogue.
The model chooses operations from typed schemas in any language; there is no keyword
router. The current native OpenCode path exposes the authorized catalogue through
a task-bound MCP broker; the structured-decision path remains the explicit fallback.
Both execute the same server operations and return verified results to the model.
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
| Routines | List schedules/history, preview cron/timezone, save a paused routine for later activation |
| System/storage | Server CPU counters/RAM, private storage usage |
| Devices | Discover allowed desktops, request services/update-availability checks, retrieve progress/results, Wake-on-LAN through an already configured relay |
| Backups/Vault | Backup/check/restore timestamps, encrypted version metadata and published entry labels; secret use requires the separate explicit Vault consent below |
| Inbox | List configured accounts; prepare an immutable mail draft requiring explicit sending approval |
| Calendar | List accounts/calendars; prepare an immutable event requiring explicit CalDAV approval |
| Media | Read the permitted library and use explicitly requested bounded media jobs; no implicit microphone or automatic playback |
| Infrastructure | Read the entered foreign IT systems with current findings, facts and upgrade plans; recording a finding, presenting a plan and running a reading command (SSH) or call (web interface, GET or HEAD) of an owner-approved guide and proposing a changing line of such a guide to the user exist only inside a conversation of the Infrastructure app; a proposal executes nothing, only the user's yes in the browser does, once; there the Notes tools work only in the systems' collections ([Infrastruktur](infrastructure.md)) |
| External APIs | Existing selected, revision-bound service operations remain available in the same loop; writes retain approval/resume |
| Language | Translation, rewriting and correction remain model abilities; dedicated document/media task paths are unchanged |
| Weather | Resolve a requested place, then read current conditions and a 1–7 day forecast from Open-Meteo, with local data time, units and source |

The exact current catalogue is `GET /api/assistant/tools`.
Builtin capabilities, effect flags, descriptions and input schemas are declared
once in `server/tool_contract.json`. Both runtimes use this contract; Python still
validates handler arguments against their actual callable types. When changing
a tool, update its declaration and run `tests/test_tool_contract.py`, which checks
every schema and description against the registered handlers. Per-request schema
constraints use copies so they cannot change another user's catalogue.

The worker starts OpenCode itself (`rust/src/engine_process.rs`) behind
`lumen-backend isolate`. The provider configuration goes only into the engine's
environment, which omits database and server credentials. Rust prepares an
isolated, temporary profile, owns the OpenCode process, and removes that profile
after reaping it; `isolate` binds the engine to the worker, so it also ends when
the worker is killed. Ordinary shared skills come from `server/native_skills.json`;
the learning skill is separately checked against the shared Desktop/Server
learning contract and is not published there.

For each reply (`rust/src/engine_response.rs`), the worker checks the required
MCP connections and skills, creates the deny-by-default session, and renews its
source and provider check before submitting a prompt. The worker owns the end of a
response, abort and ephemeral-session deletion; cancelled setup never submits
source text or records unused token counters. A run of a task has no time limit:
one rule for every run (`LIMITS` in `rust/src/taskexec_engine.rs`) ends it after
ten minutes without model output or a tool step, after 500 model steps or after
5 million tokens, each with its own message on the task, and the person may stop
it at any moment. Only the image analysis of a tool call, the storage assistant
and the test request of the provider setup keep a deadline of their own. The client and the reply loop are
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

`lumen_conversation_read` also uses `task-context`. It returns paged original
turns and receipts only from the stored conversation. The shared source checker
revalidates source versions, project membership, selected context boundaries,
quoted turns and current MCP grants before decrypting receipt contents. A source
refresh leaves old turn metadata discoverable but cannot restore its old text.
Project tool permissions are declared once in `tool_contract.json` and used by
both the native reader and the remaining worker handlers.

`lumen_about` answers questions about Lumen itself, one section per call (`lumen`,
`apps`, `settings`, `version`, `account`, `limits`). Apps, Settings areas, search
modes, limits and „Was ist neu“ come from `server/lumen_about.json`, the file the
web navigation, app catalog and Settings read; `account` reads the caller's own
model, memory, search mode, devices, service accesses by name and last provider
limit, only in a personal conversation. `lumen_tasks_list` adds, for the caller's
own failed runs only, the reason as the app shows it (`error`) and
`provider_refused`, never the provider's words.

Vorhaben, an denen Lumen arbeitet (`rust/src/initiatives.rs`, Migrationen 226, 234 und 244, skill
`lumen-initiative`): `lumen_initiative_propose` stores a proposal for an initiative of a project
(new or existing, always in a project) with goal, deadline, last day, plan, what Lumen may do and
an estimate; the conversation shows it as a card and only the person's Yes to the hash it showed
creates the state (`initiative_work`) and one routine (`routines.template='initiative'`). That
routine wakes at the Vorhaben's own wake (`lumen_initiative_wait`), when a mail of its senders
arrives, after the person answered a decision or a step of its plan (`lumen_act`), and at its last
day, where it ends as expired with a notice and no model run. Its senders (`initiative_work.senders`,
Migration 234: addresses or domains, at most 20) come from the card (`senders`), from
`lumen_initiative_wait` and from the recipients of a mail it prepares; the person changes them under
„Was Lumen weckt“ (`PUT /api/initiatives/{id}`). The Wachdienst's look (`day_watch::look`) matches the
messages the mail sync stored against them (never the person's own addresses) and wakes the
Vorhaben; there is no second mail fetch, so while the Wachdienst is off, mail wakes nothing. A run
sees the senders' mail since its previous run under `mail` of `lumen_initiative_read`. A wake waits
for the end of the quiet time, except right after the person's answer; the last day never waits.
At most `daily_limit` model runs a day (default 4, 1–8, in the zone of Lumen Notification); over it
the wake waits until 07:00 the next day and the history shows „Tagesgrenze erreicht“ once
(`initiative_work.wakes`, the newest 50 mail wakes and holds). A run has
only `initiatives::TOOLS`: its own tools, reading tools and the preparations `lumen_inbox_draft` and
`lumen_inbox_calendar_propose`, which `lumen_initiative_decision` turns into a `decision` notice with
the exact preview; the existing Inbox approval carries out exactly the stored draft or event, without
a model run, and wakes the Vorhaben. A plan change (`lumen_initiative_plan_propose`) applies only on
Yes; a step is done (`lumen_initiative_step_done`) only with the receipt of its call and a later
reading receipt from the same Vorhaben. Each run counts in the KI-Budget. Like every prepared routine (Morgenüberblick, Wachdienst) it gets no memory recall into its context: whatever it reads, it reads with a tool, so it is a receipt in the history. The history is the tool
receipts of its runs and its decided proposals; project members see plan and state, only the person
Lumen works for sees the history.

Bilanz und Lernen (Schritt 4): after each end (reached through `lumen_initiative_finish`, expired at
the last day, ended by the person) the routine starts exactly one more run, under the same holds as
its work (quiet time unless the person ended it, daily limit, KI-Budget). That run has only
`lumen_initiative_read` (now with `figures`: what the history counts up to the end – mails on their
way after a Yes, own steps and appointments carried out, unclear results, steps taken back, Yes, No
and unanswered decisions, runs on how many of its days, measured tokens, open plan steps),
`lumen_initiative_balance` (3–6 sentences by the model, stored with the figures in
`initiative_work.balance`), `lumen_memory_list`/`lumen_memory_read` and `lumen_memory_propose` for at
most three lessons. A lesson is an ordinary memory proposal of that run, kept a week for the
person's answer: „Übernehmen“ applies it as a confirmed memory (visible and deletable in the
Gedächtnis), „Nicht merken“ revokes it, and without an answer nothing is learned. Later Vorhaben read
lessons only with `lumen_memory_list` (a receipt in their history). If the Bilanz run ends without a
Bilanz, the owner asks once more (`POST /api/initiatives/{id}/balance`). Only the owner sees Bilanz
and lessons; „Als Notiz ablegen“ makes a note of it in Notes.

`lumen_news_since` (`rust/src/news.rs`) tells what changed for the caller since a moment and
what is due on a day, one area per call (`mail`, `calendar`, `tasks`, `notes`, `projects`,
`household`, `infrastructure`, `runs`, `watch` = Wachdienst notices held back without push,
`done` = tasks ticked off and Lumen's own steps (`acts`) since the moment, `decisions` = open
questions and decisions in Lumen Notification); `day` (`today`, `tomorrow`) chooses the day of
`calendar` and `tasks`. Without `area` it returns the moment, the time zone and a
count per readable area. It reuses the queries of the apps and reads an area only with the device
grant of the tool that shows it; it judges nothing. A mail's `needs_reaction` is the stored
verdict of the Inbox mail check. `infrastructure` is part of the count only for a person with
systems in the Infrastruktur app; it holds the open findings, the Störfälle that are open or were
closed since the moment (with the title of their Abschlussbericht), the runs and rounds that ended, the
Messwerte beyond their Schwelle, Lumen's plans (`waits_for_yes`), Messwerte whose value differs from
the last one before the moment (`lumen_changed` says whether a plan of Lumen ran on that system
meanwhile: the existing data show no other author) and what comes up in 60 days. Personal conversations and routines only. The moment defaults to
the last completed Morgen- or Abendüberblick, otherwise 24 hours ago, at most 31 days back.

The Morgenüberblick and the Abendüberblick are the prepared routines
`template='morning_overview'` and `template='evening_overview'` (one of each per person, a
schedule, no sources or delegated services; switched on under Heute → Mein Tag, under Heute →
Lumen bleibt dran or as a template under Routinen). Their runs get only `lumen_news_since` (and the
bounded wait), answer in sentences under the one skill `lumen-overview` (the run's system text
names which overview it writes), count as one automatic model run each in the budget and send
their notice every time, also when the text equals the last one. The Abendüberblick lies before the
one quiet time: saving or switching on a time inside it is refused, and a run that would start
inside it (a later quiet time, a run held by the budget) is left out that evening. „Vorlesen“ under
Heute → Mein Tag sends the shown text to the local voice (`POST /api/media/speak`) only on the
person's click; each part plays as soon as the voice has it, and the finished WAV takes over with
the browser's controls.

The Wachdienst (`rust/src/day_watch.rs`) is the prepared routine `template='day_watch'` (one per
person, every 15 minutes, switched on only under Heute → Lumen bleibt dran; the Routinen page leaves
it out). It keeps the one quiet time of Lumen Notification. A look counts, without a model, what is new
since the last look read to its end (mail, calendar changes, tasks due today, house events, findings,
own failed runs; `day_watch_looks`); only news starts one model run, which counts in the model
budget. The run gets `lumen_news_since`, `lumen_inbox_read`, `lumen_inbox_calendar_propose`,
`lumen_inbox_calendar_edit` and `lumen_infrastructure_wish` (a mail that asks for something about the
person's IT becomes a Wunsch in the Infrastructure app; see docs/infrastructure.md, „Wünsche“), decides under
the skill `lumen-day-watch` (the one place of the rule)
and returns notices (`hint` → kind `message`, `suggestion`) with reasons. A notice names a calendar
proposal only when this run prepared it; „Ja, so machen“ is the existing proposal approval.
`push_budget` notices a day push (when proactive push is on); the rest wait silently for the next
Morgen- or Abendüberblick (area `watch`). „Nicht mehr“ (`/api/day-watch/notices/{id}/rule`) creates a memory
proposal on the notice's run; confirmed rules reach the next run's system text.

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
  are rechecked before prior tool output is reused. Attached file references keep
  their revision checks; explicit snapshots retain their original semantics.
- Each tool call receives a durable receipt before execution. Interrupted receipts
  are not automatically replayed. Duplicate mutating requests are rejected. Existing
  app revisions, approvals, quotas and device grants remain in force.
- At most 12 app operations and 6 selected-service operations per task. Output is
  bounded. Failures return a safe error instead of exception reprs or credentials.
- `GET /api/tasks/<id>/tools` exposes the step name/state/error to authorized
  conversation readers. The conversation shows a compact expandable history, without raw inputs.
- Existing queued tasks and scheduled routines retain their previous tool scope;
  enabling this feature does not silently expand an existing automatic schedule.

## Outflow guard

One guard for every run, whatever started it (`rust/src/outflow.rs`, called from
`tool_dispatch::Tools::run` before a tool runs; stage `abfluss-20261201`). It replaces the
special case that held only in runs of the Infrastructure app.

Every tool in `server/tool_contract.json` states two things. `external` keeps its own meaning
(a write outside Lumen's data, left out of the replay rules).

- `reads_foreign`: its result can carry content that is not the person's: mail, web pages,
  files, notes, calendar entries, answers of services and systems, and what Lumen recorded from
  those (earlier turns, notifications, the state of a Vorhaben or of the Infrastructure app).
- `carries_out`: the tool itself can bring text Lumen chose to a place outside Lumen.

A conversation has read foreign content once one of its tasks has a completed receipt of a
`reads_foreign` tool or an answer of a remote MCP service in `assistant_tool_calls`, or was started
by an external event (`routine_events`). From then on, for a `carries_out` tool:

- an argument `url` must be an address the conversation has seen, compared parsed and without
  its fragment: an address in a request of the conversation (also written without `https://`), a hit of `lumen_web_search`, the
  address or a link of a page read with `lumen_web_read`, or an address in the result of any other
  call, unless Lumen itself had written that address into the arguments of a call before (a tool
  that repeats or stores what it was given shows nothing new);
- an argument `query` has at most 200 characters.

A refusal is the answer of that one call („Leitplanke Abfluss: …“, what was refused and what to
do instead); the run goes on. A conversation that has read nothing foreign is unchanged.

Not covered, by decision or still open:

- The guard knows an address as `url` and a search as `query` (`lumen_web_read`,
  `lumen_web_search`, `lumen_weather_places`); a unit test fails when another `carries_out` tool
  gains either. The other `carries_out` tools keep their own guard: `lumen_house_read` and
  `lumen_infrastructure_run` only read, `lumen_vault_request` and `lumen_vault_http_request` wait
  for the person's Yes on the exact request, `lumen_act` follows the level of its area.
  `lumen_browser_call` has none: a browser session can still be sent to any address.
- Remote MCP connections: a changing call after foreign content is not refused, except on a
  connection entered as an Infrastructure system, which only reads in every run
  ([infrastructure.md](infrastructure.md)).
- A search of up to 200 characters still reaches the search provider. A link inside foreign
  content may be opened: it was seen, not put together.
- Encrypted receipts (remote MCP answers, `lumen_conversation_read`) are not searched for
  addresses. Attachments and context a run gets without a tool call do not count as read.
- A Code turn's own shell and network are outside this guard.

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
The decision schema lists only action types currently available. If an interactive
model nevertheless selects an undelegated service, the worker dispatches nothing
and gives the model at most two corrective decisions. The model chooses the next
available tool or explains the unsupported action itself. Repeated invalid choices
fail closed; operation budgets, revocation and approval rules remain unchanged.
There is no service-name, language or smart-home keyword routing.

The Server assistant has the generic Vault HTTP/RPC executor described below,
including bound response values and JSON/form bodies for multi-step authentication.
The native Desktop additionally has local browser-login and SSH executors;
interactive browser, SSH and MFA continuation remain unavailable on the Server.
Those gaps do not imply a saved login is absent and do not justify asking for its
secret in chat or converting a password into an API token. Additional execution
capabilities require current user consent and a generic isolated executor.

## Opening Drive results

Both `lumen_files_search` and `lumen_drive_search` return `open_url` and
`download_url` alongside existing metadata. The shared Drive bridge and MCP read
use the same result. Both search tools are also available through the native
engine MCP binding, with the same per-call capability and audience checks.
Answers should link the file name using the returned `open_url` value, with the
file name as the Markdown label (not the literal text `open_url` as a URL).
The relative `/?app=reader&file=<id>` route opens the existing Lumen Reader
(PDF, images, text and media; unsupported formats offer a download).
`/api/files/<id>/content` is the authenticated download, not a public share.
Neither URL contains credentials or reads file contents into the model. The
current session and file permissions are checked again when opening it; a task
attachment is not needed to open or read a currently permitted Drive document.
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
