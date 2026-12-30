# Lumen acts: levels and steps

A run nobody watches may take small steps in the person's areas. What a step may do is set by the person for each
area, not by the model (`rust/src/acts.rs`, table `action_levels`).
The person's own computer is not an area and not a step: for it only its switch and the gate in
[Running commands](../deploy/code-execution.md), section “On the person's computer”, apply.

As of 01.12.2026 (stage “Tool catalogue”): this applies to every run nobody watches in the same way, not to one
kind of run. Whether someone is watching is stored once on the task (`tasks.watched`, default
“not watching”, migration 261) and is written when the task is created (`task_create::mark`), nowhere else
and never from a key prefix: only what the person triggers and sees running themselves in a signed-in session
counts as watched (a message in a conversation through web or mobile app, a question in the
project conversation, the question typed by the person and the button pressed by the person in the
Infrastructure app, a follow-up question in the Inbox, a Code turn, answering a
notification; in the desktop application only with its second key, see below). Everything else runs unwatched: routines (schedule, event, webhook, “Run
now”), a button of the Infrastructure app pressed by someone who helps look after the
inventory, the window of a standing permission, a threshold violation, an event
of a system and the report of an incident, steps of an automation, the schedule of a project and a
paired device without a person. A table of all paths is in `tests/test_run_origins.py`; a new path
breaks it until it is classified. Existing tasks read as “not watching”.

A redo inherits the classification of the original: what nobody watched is also redone unwatched
(`task_rerun`). A follow-up turn of the person in a conversation that has already carried foreign
content (such as a mail that was read) is, however, a watched run like every chat: they typed
anew and see it running; the foreign content in the history is known to them. When the owner takes over a member's
text by a follow-up turn or a redo, that is their own action with their catalogue.

**Desktop application (as of 01.12.2026, migration 263):** The person types in the conversation of the desktop application,
and a paired computer can at the same time carry programs (an MCP client, the local engine) that send a task with the same
device access. The device access (`devices.token_hash`) therefore never gives “is watching”: a
task through it counts as a paired device without a person (`Device::Paired`, `access.rs`, `begin_paired`) and,
unwatched, gets the changing tools by the level of their area, and proposals. For the person's
conversation there is a **second key** of the same device (`devices.seat_hash`, only the hash is stored):

- **How it is created:** only when pairing or re-pairing that the person started in the browser (or on the phone) and
  whose code the desktop application shows (`auth_pairing::approve`, the only place that writes it; the request carries
  `seat: true`, the preview reports `seat_v1`). Re-pairing replaces the key, a re-pairing that does not ask for it
  (an older application) deletes it. It cannot be derived from the device access: neither `session-ticket`,
  `exchange` and `renew` (they only issue cookie sessions) nor any other path of the device access
  create, renew or read it (`tests/test_desktop_seat.py`).
- **Where it is accepted:** where a task is created (`POST /bridge/tasks`, `Database::begin_seat`; the check of the
  task's model in `provider_models::available` opens its own transactions with the same headers and therefore
  accepts the key too), and for the ticket of an app session (`POST /bridge/apps/session-ticket`, see below).
  The service of the desktop application sends the task and the ticket with the key; if the server answers
  with any 401 (the key was replaced by a re-pairing, or the server does not know keys), it
  sends the same request once with the device access alone. A revoked device thus gets 401 twice and nothing
  more; every other response, including an error, remains the answer to the key. A 401 comes before any effect
  of the route, so the repetition creates nothing twice.
  Every other path, including MCP (`paired_tasks.rs` calls `create_by_program`), files, synchronisation, reading,
  stop and `session-renew`, does not accept it (401). History, result and stop of the conversation go
  with the device access. The key gives the same rights as the device access, at most those of the person
  in the browser; it serves only to tell them apart, and the device revokes it along with itself (`revoked`).
- **Permissions:** A device session takes the person's permission (and likewise their rejection of a proposal and
  their taking back) only with the key (`RequestTransaction::person_key`, checked in one place:
  `task_approvals::needs_key`; `tests/test_run_origins.py` counts the callers, a new path breaks it). With the
  device access alone, even through an app session issued with it, the server answers with 403 and the text
  “A permission only counts with the person's key …” together with the way to reconnect, even if the person has granted
  the capability for the device. This applies to
  - the bridge: `POST /bridge/tasks/{id}/approvals/{proposal|call|tool}/{id}` (proposal, service call or one-time tool permission of a task),
  - the windows of the desktop application (`Device::Desktop`): proposals of the Code app (`POST /api/proposals/{id}/approve`,
    `DELETE /api/proposals/{id}`, `POST /api/proposals/{id}/undo`), releasing a mail draft for sending
    (`POST /api/inbox/drafts/{id}/approve`) and approving a calendar change
    (`POST /api/calendar/proposals/{id}/approve`), both in the Inbox app, and in the chat window allowing
    a held change by Lumen as well as taking it back (`POST /api/acts/{id}/decision`, `…/undo` for one step, `POST /api/acts/decision` and `/api/acts/undo` for a card; see below), and a change Lumen proposed in a run of that chat (the proposal routes above, with the device's rights to what it changes),
  - in every window, whatever counts for the person or lets others in: confirming a memory entry
    (`POST /api/memory/permissions`, `POST /api/documents` with `confirmed`), adding someone to a project or
    setting their role (`PUT /api/project-collections/{id}/members`), sharing a calendar or changing the role
    (`POST /api/calendar/local/{id}/shares`, `PUT …/shares/{grant}`), adding someone to a shared vault
    (`POST /api/vault/shared/{id}/members`), adding people to a group or letting someone co-manage it
    (`POST /api/chats/{id}/members`, `…/members/{person}/admin`). Without the key the answer is the same whether the
    named thing exists or not.

  Reading and ordinary editing in the windows stays, as does everything that releases nothing: rejecting a draft,
  restoring it or cancelling the sending, rejecting a calendar change, taking back a confirmation or share,
  leaving. Switching on a flow needs no key in the chat window, as on the phone.
  Existing releases remain in place and
  take effect only with the key; reading the waiting confirmations still works with the device access. The
  desktop application sends its confirmations through the service with the key, and its windows obtain sessions with
  it. Before this the following applied: a program with only the device access could create an unwatched task and confirm
  its proposals itself, or obtain an app session and with it confirm proposals, release drafts for
  sending and approve calendar changes. A window of another app
  gets exactly the area of its app (`desktop_area`). The chat window carries the rights its device holds, like the
  phone (`access.rs`, `Device::app_window`), and its requests get through nowhere that the phone is turned away
  (`Device::phone_like`, `tests/test_chat_window_like_phone.py`). A run started by a message from this window
  has, like every task started on the computer, the tool rights of the computer (`access/tool.rs`,
  `tool_device`), not the narrower ones of the phone. The device is read on every request, so a right that is taken away
  ends at once. With the right `tasks` it shows and answers the steps by level (“Change by Lumen”, `/api/acts`), the
  proposals and one-time permissions of a task and, with `services`, the service calls (`service_access::begin`):
  every permission with its key. Waking the conversation after their answer (`acts::woken`) also runs in this
  session. The window takes back a file only if the device also holds `drive` (for Photos `photos`), like the phone
  (`file_upload::mobile_lock`). Infrastructure plans are not decided in this window: the person does that in the browser or
  on the phone. Deliberately not covered
  remain the releases from the vault (`vault_use::approve`, `mcp_vault::approve`, area `vault_sync`): their body carries the
  decrypted secret of the vault, which a program with the device access alone does not have.
- **Without the key the run says so itself (migration 265):** For a task that the
  person types in their desktop application and for which they could have shown the key and did not show it,
  `task_create::mark` additionally writes `tasks.device_key_missing`: for a bridge route that offers the key and only saw
  the device access of a desktop without the key (`begin_seat` then sets `lumen.seat` to `off`, with the key to `on`), and
  for an app session that was issued without it. Not for programs: MCP (`create_by_program`), redo and project questions
  through the bridge (`begin_device`) and every other route without a key offer set nothing, because no key was missing there
  (`tests/test_desktop_seat_reason.py`). The command line `task` sends to the same route as the conversation
  (`POST /bridge/tasks`) and only the device access. If the desktop has a key, the conversation always sends it;
  the device access alone is then a program, and its run does not count as “key missing”. If the desktop
  has none yet, the server cannot tell the two apart, and the run of the command line also gets the note.
  This changes only the reasoning given in the run, not rights. A
  changing tool (`effect: changes`) follows in such a run, as in every run nobody watches, the level of its
  area. The reason and the way (“This conversation is running without the person's key: their desktop application has
  not been reconnected yet …, Settings → Server & connection → Disconnect, then in the server under Devices
  ‘Restore connection’”) are stated by the rules a run nobody watches receives (`acts::KEY_MISSING`), so that
  the model can tell the person. Other runs nobody watches (routine, event, MCP) do not get this sentence.
  **What the Code app can still do without the key:** its windows work, and the Code turn reads, plans and edits
  with the engine's own tools (files, shell in the project's profile; they do not run through the
  tool catalogue). Not offered to the model are the catalogue tools that change at once and have no
  area: `lumen_code_git` and `lumen_code_ports`. The other changing tools (`lumen_notes_create`, `lumen_drive_edit`,
  `lumen_project_*`) follow the level of their area, reading (`lumen_code_material_read`, `lumen_code_result`) stays.
  Commands in the project folder (`lumen_computer_run`) apply as in every run nobody watches: after private and
  foreign content without network. Until reconnection the model therefore changes neither Git nor ports; the buttons of the
  interface are not affected.
- **App sessions (`Device::Desktop`, migration 264):** They, too, can be issued with the device access alone
  (`session-ticket` → `exchange`), so they do not count as the person by themselves. The ticket therefore
  accepts the key as proof and writes `desktop_app_logins.seated`, once and nowhere else;
  `exchange` takes it over with the ticket, and `session_transaction` sets `lumen.seat` for every request of this
  session. `session-renew` takes only the device access and never changes the mark: a session is never
  upgraded. A session issued with the device access stays valid and works as before; its
  tasks (project conversation, Code turn, Inbox question in the desktop application) count as “not watching” until
  the application is reconnected and its windows obtain sessions with the key. Existing sessions
  read as issued without the key. Browser and mobile app (the person's own sign-in) are not affected.
- **Effect:** For a session bound to a device, `task_create::mark` writes (“is watching” for
  `Device::Paired` and `Device::Desktop`) only if the transaction began through the key or the app session
  was issued with it (`lumen.seat`, set only for this transaction). The client cannot set it: the
  task has no such field, every unknown field is rejected.
- **Older application, way back:** An application without the key keeps working unchanged; its tasks count
  as “not watching”. An application with the key against a server that does not know it (rolled back)
  gets the server's generic 401 and then sends the same task with the device access: conversation and windows
  keep working, their tasks count as “not watching”, and `seat.json` can stay (the service then reports
  “rejected”, and the interface shows its one quiet line).

- **30 days from the last confirmation (target picture, decision 13; migration 296):** The key counts only until
  `devices.confirmed_until`. Connecting is a confirmation; after that the person confirms with one click in the browser
  under Devices (“Confirm for 30 days”, `POST /api/devices/{id}/confirm`), without disconnecting. Neither the desktop itself
  nor the phone can do that. Connections that exist at the time of the update start their 30 days with the migration. After
  expiry everything stays connected and Lumen keeps answering; its tasks count as “not watching”
  (`tasks.device_confirmation_expired`, the run tells the person the reason; a step follows, as in every
  run nobody watches, the level of its area, “without asking” included), and a permission given through the desktop is
  rejected. It is checked on every request, even in an app session already issued. The device list names
  `confirmed_until` and `confirmation_expired`.
  **The click works backwards** (Decision of 09.12.2026): as long as the device is confirmed again, what was asked there
  during the lapse counts as theirs again (`task_create::confirmed_desktops`): wake-ups of these conversations reach
  their computer, even those set during the expired time, and “Redo” on such a question
  is a task they watch if they trigger it themselves. What a program started never counts that way.
- **Ticket and visibility (review 01.12.2026, finding 5):** The ticket proves the caller a second time in the
  transaction that writes it (`auth_desktop::ticket`, `prove`): a re-pairing in between cannot yield a ticket with the
  mark of an invalid key (its `permissions_revision` is outdated anyway). The device list
  (`GET /api/devices`) names `conversation_key` per device (yes or no, never the key), the device page shows it
  as “Conversation on the desktop”, and the pairing dialog says that for 30 days Lumen treats what you type
  there in the conversation as in the browser.
  When pairing, the key passes once through the Python process of the desktop interface (`pairing_request`, then
  `save_seat`) before it lies in `seat.json`; in operation only the Rust service reads and sends it.
- **Order of the rollout:** (1) the desktop update: it works against the old server unchanged, because without
  a key it sends everything with the device access, and an old server ignores the request `seat: true` when pairing;
  (2) the server (migrations 263 to 265): an application without a key keeps working, its tasks count as
  “not watching”, and confirmations need the key from then on; (3) reconnect once (“Restore
  connection” in the server). The server before the desktop update would leave confirmations and the windows without a
  notice.

**The limit, honestly:** The separation stops a program that was given only the device access (the
MCP entry of the engine and `mcp-config` carry only it): it cannot send a task as the person's conversation and
cannot give any permission on their behalf, neither on the bridge nor through an app session it issues itself. Its
direct MCP tool calls outside a task also no longer count as watched since 02.12.2026
(`access/tool.rs`, `reader_tool`; [below](#the-paired-mcp-access-outside-a-task-02122026)): what changes at once
is refused, reading and preparing remain. It does not stop a
program that runs as the same user on the computer and may read the user's files: the
key lies in `~/.config/lumen-server/seat.json` (0600), and the local engine has no
file system sandbox. Whoever can read the file can act as the person, as can a program that may send input to the
conversation window. This is the same trust boundary as for the device access itself. A connection
through `pair --file` or the export (`POST /api/devices`) gets no key: nobody confirms in the
browser there. Its conversation and its app sessions work, but count as “not watching”.

## The paired MCP access outside a task (02.12.2026)

A tool call through `/mcp/` with the device access belongs to no task (`access::Database::reader_tool`; also
`lumen_server_read`, `lumen_service_call` and `lumen_server_translate` pass through there). Until 01.12.2026 it counted as watched
(“a call without a task is theirs”), although any program on the computer can hold the device access: the local
engine, every MCP client. That is why the gate `acts::offered`, the levels of the areas (`acts::hold`) and everything that
presupposes “nobody is watching” did not run there, and tools that change something took effect at once, limited only
by the device capabilities. Decision of the user of 02.12.2026: a call through this access counts as “nobody is watching”.

- **Who counts as watched:** `reader_tool` sets `watched` according to the kind of device, like `task_create::mark`: an authenticated mobile reader
  (`Device::Mobile`) works in the personal session; the device access of a paired computer
  (`Device::Paired`) never. The device access has no key of the person that could prove anything else, and
  no browser session comes this way: it changes through the interface's own routes, not through tool calls
  without a task. App sessions of the desktop (`Device::Desktop`) call nothing here.
- **The same gate:** `acts::offered` makes the decision by the tool's `effect` and `area`, with no second rule. Without a task it only lacks
  the things a run has: what a run has read (`exposed`: a call without a task has read nothing), the
  reason “without a key” (`device_key_missing`) and the draft in the collection of the Infrastructure app (`records_in`). Reading remains. A preparation (`proposes`)
  remains as long as its area is more than “read only”. What changes at once (`changes`) is refused. Device-specific tools are marked with `device_only` in the shared contract. Only the device access sees these entries. Without a valid classification the gate refuses the call.
- **The text** (`acts::OUTSIDE_TASK`) says that nobody is watching through the device access, that nothing was changed, and
  names the two ways: the person has it done in a conversation on Lumen Server, or the program passes the
  request to the server with `lumen_server_submit` as a server task. That task also runs unwatched: there
  a change follows the level of its area: it waits for the person's permission or runs with a way back (`acts::hold`). The MCP endpoint otherwise keeps every
  error opaque (“Error executing tool …”); it passes on this text and the “read only” one of a preparation
  (`acts::refusal`), because the model needs the way.
- **Services:** `lumen_service_call` still reads (GET). A changing operation no longer creates the browser approval,
  but is refused with the same text (`service_calls::propose_as`), while a run nobody watches keeps the change as a
  card for her. The server determines the method from the stored service operation. With an external program it does not know the content read before. A call assembled externally could pass this content on to the service. For a change, therefore, a personal conversation with subsequent approval is intended.
- **Transcript, script and reading aloud:** A paired program receives the refusal for a direct call. It can, for example, give the recording as a file reference with “Transcribe this recording” to `lumen_server_submit`. This handover starts only an ordinary task with its rights. The input does not guarantee a finished media file. The personal server conversation is available for direct media creation.
- **Notification:** `lumen_notification_send` remains (`records`), but, like that of a run nobody watches, counts as
  spoken on its own: the person's choice for such notices applies, and it waits for their quiet hours
  (`notification_tool::send`).
- **What does not apply:** The outflow guard (`outflow::guard`) and `acts::exposed` read the records of a run. A
  call without a task has none: they do not take effect here, and the program already holds the data it reads through this
  access anyway. `lumen_house_read`, `lumen_house_call`, the tools for a task's services and those
  of the Infrastructure app do not exist on this access.

| MCP name | Effect | Checked tool or reason for own access | Before | Paired computer now |
|---|---|---|---|---|
| `lumen_server_status` | reads | – Device status after sign-in | reads | reads |
| `lumen_notifications_list` | reads | `lumen_notifications_list` | reads | reads with device permission |
| `lumen_notification_state` | changes | `lumen_notification_state` | took effect at once | refused, server task possible |
| `lumen_notification_send` | changes | `lumen_notification_send` | notification | respects choice and quiet hours |
| `lumen_notification_remind` | changes | `lumen_notification_remind` | took effect at once | refused, server task possible |
| `lumen_server_sync` | reads | – Synchronisation of the own device | reads | reads |
| `lumen_server_submit` | creates a task | – Task bridge with device permissions | creates a task | creates a task |
| `lumen_server_task` | reads | – Task bridge, the device’s viewing right | reads | reads |
| `lumen_server_cancel` | changes | – Task bridge, cancel an accessible task | changes | only with the existing device access |
| `lumen_server_complete` | changes | – Task bridge, complete an assigned task | changes | only with the existing device access |
| `lumen_server_propose_change` | prepares | `lumen_server_propose_change` | proposal | only above “read only” |
| `lumen_server_routine_preview` | reads | `lumen_server_routine_preview` | reads | reads with device permission |
| `lumen_server_routine_edit` | changes | `lumen_server_routine_edit` | took effect at once | refused, server task possible |
| `lumen_server_routine_history` | reads | `lumen_server_routine_history` | reads | reads with device permission |
| `lumen_server_routines` | reads | `lumen_server_routines` | reads | reads with device permission |
| `lumen_server_routine_create` | prepares | `lumen_server_routine_create` | proposal | only above “read only” |
| `lumen_server_routine_enable` | changes | `lumen_server_routine_enable` | took effect at once | refused, server task possible |
| `lumen_server_open_artifact` | acts on the device | – Task bridge, file request on the desktop | acts on the device | acts on the device |
| `lumen_server_projects` | reads | `lumen_projects_list` | reads | reads with device permission |
| `lumen_server_project` | reads | `lumen_project_read` | reads | reads with device permission |
| `lumen_server_project_create` | changes | `lumen_project_create` | took effect at once | refused, server task possible |
| `lumen_server_project_update` | changes | `lumen_project_update` | took effect at once | refused, server task possible |
| `lumen_server_project_link` | changes | `lumen_project_link` | took effect at once | refused, server task possible |
| `lumen_server_project_unlink` | changes | `lumen_project_unlink` | took effect at once | refused, server task possible |
| `lumen_server_project_resources` | reads | `lumen_project_resources` | reads | reads with device permission |
| `lumen_server_project_tasks` | reads | `lumen_project_tasks` | reads | reads with device permission |
| `lumen_server_project_task` | reads | `lumen_project_task_read` | reads | reads with device permission |
| `lumen_server_project_task_create` | changes | `lumen_project_task_create` | took effect at once | refused, server task possible |
| `lumen_server_project_task_update` | changes | `lumen_project_task_update` | took effect at once | refused, server task possible |
| `lumen_server_project_task_remind` | changes | `lumen_project_task_remind` | took effect at once | refused, server task possible |
| `lumen_server_project_task_archive` | changes | `lumen_project_task_archive` | took effect at once | refused, server task possible |
| `lumen_server_project_task_actions` | reads | `lumen_project_task_actions` | reads | reads with device permission |
| `lumen_server_project_task_start` | changes | `lumen_project_task_action` | took effect at once | refused, server task possible |
| `lumen_server_project_task_result` | reads | `lumen_project_task_result` | reads | reads with device permission |
| `lumen_server_translate` | creates a task | `lumen_server_translate` | translation task | task with nobody watching |
| `lumen_reader_marks` | reads | `lumen_reader_marks` | reads | reads with device permission |
| `lumen_service_catalogue` | reads | `lumen_service_catalogue` | reads | reads with device permission |
| `lumen_service_call` | reads / changes | `lumen_service_read` / `lumen_service_propose` | GET or browser approval | GET allowed, change refused |
| `lumen_inbox_accounts` | reads | – Accounts of the device owner | reads | reads |
| `lumen_inbox_folders` | reads | – Mail transport with device permission | reads | reads |
| `lumen_inbox_messages` | reads | – Mail transport with device permission | reads | reads |
| `lumen_inbox_message` | reads | – Mail transport with device permission | reads | reads |
| `lumen_inbox_read` | reads | `lumen_inbox_read` | reads | reads with device permission |
| `lumen_inbox_attachment_read` | reads | `lumen_inbox_attachment_read` | reads | reads with device permission |
| `lumen_inbox_organized` | reads | `lumen_inbox_organized` | reads | reads with device permission |
| `lumen_inbox_search` | reads | `lumen_inbox_search` | reads | reads with device permission |
| `lumen_inbox_thread` | reads | – Mail thread with device permission | reads | reads |
| `lumen_inbox_contacts` | reads | `lumen_inbox_contacts` | reads | reads with device permission |
| `lumen_inbox_contact_save` | changes | `lumen_inbox_contact_save` | took effect at once | refused, server task possible |
| `lumen_inbox_contact_archive` | changes | `lumen_inbox_contact_archive` | took effect at once | refused, server task possible |
| `lumen_inbox_recipients` | reads | `lumen_inbox_recipients` | reads | reads with device permission |
| `lumen_inbox_labels` | reads | – Labels of the device owner | reads | reads |
| `lumen_inbox_organize` | changes | `lumen_inbox_organize` | took effect at once | refused, server task possible |
| `lumen_inbox_rule_prepare` | prepares | `lumen_inbox_rule_prepare` | proposal | only above “read only” |
| `lumen_inbox_draft` | prepares | `lumen_inbox_draft` | proposal | only above “read only” |
| `lumen_inbox_calendars` | reads | `lumen_inbox_calendars` | reads | reads with device permission |
| `lumen_inbox_calendar_events` | reads | `lumen_inbox_calendar_events` | reads | reads with device permission |
| `lumen_inbox_calendar_search` | reads | `lumen_inbox_calendar_search` | reads | reads with device permission |
| `lumen_inbox_calendar_availability` | reads | `lumen_inbox_calendar_availability` | reads | reads with device permission |
| `lumen_inbox_calendar_edit` | changes | `lumen_inbox_calendar_edit` | took effect at once | refused, server task possible |
| `lumen_inbox_calendar_propose` | changes | `lumen_inbox_calendar_propose` | took effect at once | refused, server task possible |
| `lumen_calendar_accounts` | reads | `lumen_calendar_accounts` | reads | reads with device permission |
| `lumen_calendars` | reads | `lumen_calendars_list` | reads | reads with device permission |
| `lumen_calendar_events` | reads | `lumen_calendar_events` | reads | reads with device permission |
| `lumen_calendar_propose` | changes | `lumen_calendar_propose` | took effect at once | refused, server task possible |
| `lumen_media_library` | reads | `lumen_media_library` | reads | reads with device permission |
| `lumen_media_transcribe` | changes | `lumen_paired_media_transcribe` | took effect at once | refused, server task possible |
| `lumen_household_entries` | reads | `lumen_household_entries` | reads | reads with device permission |
| `lumen_household_save` | changes | `lumen_household_save` | took effect at once | refused, server task possible |
| `lumen_speak` | changes | `lumen_speak` | took effect at once | refused, server task possible |
| `lumen_server_tools` | reads | – Account catalogue by device capabilities | reads | reads |
| `lumen_server_read` | reads | Target tool from the read catalogue | reads | reads with device permission |
| `lumen_server_code_list` | reads | `lumen_code_list` | reads | reads with device permission |
| `lumen_server_code_read` | reads | `lumen_code_read` | reads | reads with device permission |
| `lumen_server_code_prepare` | prepares | `lumen_code_prepare` | proposal | only above “read only” |
| `lumen_server_code_preview` | reads | `lumen_code_preview` | reads | reads with device permission |
| `lumen_server_code_start` | changes | `lumen_code_start` | took effect at once | refused, server task possible |
| `lumen_server_code_control` | changes | `lumen_code_control` | took effect at once | refused, server task possible |
| `lumen_server_code_activation` | changes | `lumen_code_activation` | took effect at once | refused, server task possible |

The regular mobile sign-in issues a session for the app. The person signs in or confirms the pairing in their already signed-in browser session. The server takes the device kind from its device record. The device token of a computer belongs to its own record. At mobile sign-in Lumen stores a session marker there and issues no MCP device key. A live mobile session assigned to this account and device is the precondition for mobile access. The server checks the person's sign-in; there is no hardware attestation. The statement that a phone can file a proposal through `lumen_server_propose_change` does not hold for the regular app sign-in. It has no device bearer. Even with a bearer issued only in a test, the task bridge refuses access to the mobile task. On a paired computer a valid task reference can only create a proposal; at “read only” that is blocked too.

The desktop application
itself does not call this access (its synchronisation, tasks and actions go through `/bridge/…`); it is used by the
local engine with the entry `lumen-server` and by every program to which `mcp-config` gave the file `opencode-mcp.json`.
`tasks.initiator_id` records who triggered the task. If it differs from the owner whose rights the
run uses (a member who starts a button in the shared inventory), the run gets only what both are entitled to:
tools of the shared inventory (`members`, among them the Notes tools that work there only
in the collection of the Infrastructure app) and `shared`, nothing personal of the
owner and no direct changes (`Tools.member`, `permitted`). This is the only way in which one
person triggers a run in the name of another (`infrastructure_shares::enter`; a run that the
Infrastructure app begins on its own while someone may “manage” the inventory has the same limit, `tool_dispatch::bestand_only`); project conversations and
runs belong to the member themselves and are under the rule “others read along” (`project_chat::shared`).
A member continues only their own conversations, not the owner's, and their run reads no projects of the
owner. If a member is set, they are always written as the initiator (`classify`).

## The switch “Act on its own”

“Without asking” applies only if the person has switched on “Act on its own” under Today → Lumen is following up
(`action_levels.autonomous`, default off, migration 261; they set it only in
their session, no tool). If it is off or never set, every area counts at most as “change with
permission”, even if “without asking” is stored (`acts::effective`). Without a stored level,
“change with permission” applies everywhere. Only the person changes both values.

Even with the switch on and “without asking” the following applies: if the run has read foreign content, at most “change with permission” takes effect for its
changes (`acts::hold`). What decides is the same determination as for the
outflow guard (`outflow::foreign`, the SQL function `lumen_run_foreign`): a completed receipt of a
tool with `reads_foreign: true` in the conversation, or of a tool with `reads_foreign: "content"` whose
answer reported foreign content (`holds_foreign`: notes and memory, project list and project, Devices & contracts, earlier turns, the areas notes and runs of
`lumen_news_since`; what the person or a clean run wrote themselves does not count; the list of tasks and the
history of a routine always count), the answer of a remote service or an
external trigger (`routine_events`), plus attachments and sources handed along and foreign content in the task of the
Infrastructure app. Where the origin is unclear, the protection from the first step still applies there. There is only this one determination (see [Tools](assistant-tools.md), sections “Outflow
guard” and “Where content comes from”). A step that the person permits writes what the run read:
the permission makes nothing one's own (`acts_tool`). A
proposal is created, nothing changes before the permission, and the answer to the model says why
(`held`). Otherwise an instruction in a mail could make a run change something without permission. This applies to every
tool that changes something in the contract (`effect: changes`, with an area and without `needs`; bookmarks through `holds_after_foreign`
in the contract, `lumen_drive_pdf_export` through its own path). Each of these changes waits as a step of kind `tool` with the call exactly as Lumen made it (`acts::tool_step`). The permission then executes the same
tool (`acts_tool`, even if the run has already ended). Whether it can be taken back is said by the contract and with it
by the card beforehand: the property `undo` of every `changes` line names the reverse operation (`acts::WAYS`) or `false`,
`tool_step` writes it as `back` into the step. A tool with a reverse, when it runs on the permission
(`ToolCall::allowed`), puts `_undo` with the operation and what it needs (revision afterwards, values before) into its result
(`acts::way_back`); `acts_tool` takes it out and keeps it in `acts.undo`, never in `acts.result`, so it does not reach the
model. If the tool changes the revision of a project or a mail, it adds `target`, `from` and `to`: several steps of one card on the same project or the same mail thereby recalculate the revision from “when held” to “now” when permitted (`acts::chain`, only over the completed steps of the same card; what someone else changed in between remains a conflict), and taking back runs in reverse order over the same chain (`acts::chain_back`). “Take back” then goes through `undo.op` (`acts::reverse`), the list reports `can_undo` only for steps with
`undo.op`; without `op` it stays at “This cannot be taken back.” (migration 400). The same permission does not count twice, the same call twice waits only once, unless one of them would reach other people and the other not (her permission runs with the rights of the run’s device, so a meeting moves along from one device and not from another: two cards). Where the run that holds the step has ended and a later one asks for the same change (“Try again”, `acts::hold`), the step and its notice go over to that run, so that it is the one that says that something waits. When they stop that later run, what an earlier one had prepared goes back to it (`acts::hand_back`); what ends a routine or an automation ends it too. A creation that a waiting step takes away again (a whole appointment cancelled, a thing binned) is not the change that is asked for next. A step that builds on one that still waits (`makes` in the contract: the new project, note, folder or appointment in a Lumen calendar gets the id of its step, and the next call names it) stands on one card with it, so that one permission takes both through in that order, a declined or failed first one takes the second with it, and taking back runs the other way round. The later one can be allowed no longer than the earlier one. Where the run that holds the first one has ended, its card comes over to the run that asks now (`acts::join_cards`), unless that would change more than where it stands: a run from another device or with other rights (her permission runs with the rights of the step’s run), a card already answered in part, or one an automation waits for stays as it is, and the later step waits on a card of its own until the first is allowed. The card of a change of an appointment that is not in the calendar yet says how it stands by what the waiting step asks for (`calendar_tool::not_made`). An appointment in a connected calendar is no such base: its server gives the id. A change of an appointment is refused while another one of it waits, also within one run, because the card of the second is built without the first (`calendar_tool::alone`); only cancelling an appointment that is not made yet joins it. Taking such a change back is a change of the appointment too: a change is refused while its take-back waits (of one time of a series, only a change of that time), and a take-back while any change of the appointment waits, since it goes by the revision of the whole series. Two take-backs chain (`acts::chain_back`) and may wait together. A step that still waits can be withdrawn by Lumen instead (`lumen_code_control`, `action: undo`, `acts::withdraw_step`): nothing of it is made and the person is asked nothing, also after foreign content. That goes only for a step of the calling run or, while the person watches, of its conversation, for none that another waiting step builds on, and for none of an earlier run that an automation waits for (`code_flow::awaits_turn`), since the automation goes on with her answer; a turn they watch is told which steps still wait (`acts::waiting_notice`). Cards and work steps call it withdrawn, and their tap on an old card does no harm. The house (`lumen_house_read`, a
service answer) and an event like “front door open” count too.

One change waits although nothing foreign was read: switching on a routine whose text carries the mark `after_foreign`.
It is held in every run, also a watched one that read nothing foreign, because her card is where she
sees that text ([Tools](assistant-tools.md), `lumen_routine_edit`).

**A card with several steps is one request.** The page sends permitting, rejecting and taking back of a card as `POST /api/acts/decision` (`{ids, allow}`) and `POST /api/acts/undo` (`{ids}`) with the steps it has seen, in the order of the card (taking back: the newest first, `acts::chain_back`). The server answers them one after another, each like the single route (`acts::answer`, `take_back`: the same rights, the same receipt), in one request that belongs to it and not to the connection (`telemetry::owned_request`): if the page is gone right after the tap, all steps are answered nonetheless and the conversation learns of it once. Permitting and rejecting stop at the first refused step (409, no longer open): the steps before stay answered, the rest stays on the card, and the answer names the reason as with the single route. Taking back stops at none: what cannot be taken back (409: changed since, no way back, no longer done) stays, every other step is taken back, and the answer then says so: the first such reason where nothing was taken back, otherwise that part of the card was. What stayed is what the card still shows as done; a step whose mailbox answered unclearly shows as “not sure it worked”. A mailbox that does not let Lumen in is asked once per card (`acts::undo_card`, `acts_mail::UNREACHED`): its other steps stay done, and the way back stays open (each try the mailbox refused has its own key). An empty list or a step named twice is not a card (422): nothing is answered for it. The steps of one card must not run at the same time: their order carries the chain. Only reading the answer takes a write slot (`notes::work_slot`, one of two for all write paths): while a tool is running, neither the single route nor the card holds one, when permitting as when taking back. A step of minutes thus slows nobody's writing. Their message (`tool_approval::reply`) goes on afterwards, as its own request.

**The card shows every step of its run.** `GET /api/acts` alone holds the newest fifty steps and, besides, every one that still waits. The card of a run and the lines under a message in a chat therefore ask with `?tasks=<run>,<run>` and get every step of those runs, however many (`acts::list`). The card scrolls its waiting steps, and its lines of done and failed steps count equal ones once (“Create note (500×)”).

**Only their own stop ends what a run prepared.** A run that fails (a limit, a stall, the model provider) or is interrupted by a restart keeps its held steps, its Vault requests and a message it prepared: they can allow them as long as the step, request or card is open (`access::unstopped!`, every state but `cancelled`; rights, device, routine and project role are checked as always). A Vault request belongs to the run, not to the attempt that made it: a restart or a service’s answer puts the run into its next generation and their consent still holds; a handoff to another device ends it (`vault_use::bound`). Allowing a message is what sends it (`runs_on_yes`, `tool_approval::outlives!`), so the run stays failed; a card whose permission only lets the run go on (a command on their computer, a repeat, a service’s question) ends with its run. These cards show where they read the run: in the chat also beside the repeat that replaced the run, and on the page of a later turn of the conversation (`asks_before` of `GET /api/tasks/{id}`, the runs `taskexec_resume::earlier_runs` names, which is also what tells that turn that the change still waits). If they stop the run, its held steps are declined at once (`acts::stopped`); a run that ended as `cancelled` in any other way (stopped routine, withdrawn right) has its steps declined by the clock (`acts::tidy`), and none of them is offered meanwhile (`can_decide`). Deleting a routine counts as a no to every question of its runs that is still open (`routines::delete`): a run that still waits is stopped as with “Stop run”, and of a run that is over its held steps, plans, prepared message, Vault requests and proposals are declined. A run that is working, and one that only waits for work, goes on, its held steps, plans, Vault requests and proposals declined; what they asked themselves in such a conversation stays. A stop, like a rejection, also declines the steps elsewhere that build on what will now not be made; a conversation whose last open step that was is woken (below), the stopped one is not.

**After their answer the conversation learns how it turned out.** A run that holds a change ends its answer with “waiting for the permission”
(`acts::hold`); by the time of their answer it is long finished. Therefore `acts::decide` wakes the conversation once (`wake::allowed`) as soon as the last step
of the card is answered and they have permitted or rejected at least one: a turn after the last one that nobody observes, with the outcome of each
decided step as data (done with the tool's answer, failed with the error, unclear without retry, rejected: not executed and not to be proposed again
on its own). Of a card with many steps the text first gives the sums (not done, unclear, declined, done), then the lines of what did not work, is unclear or was rejected, and only then the done ones, up to the limit of the text (`wake::TEXT`). The text also tells the model that they themselves decided in this conversation and read the answer there. It is the same way as every
wake (`wake::publish`, a row `routines` with `origin='lumen'` that ends in the same instant), and the turn appears in the interface as
“Resumed automatically”; the person does not see its text as theirs (`engine_trace.woken`, in the history too). On the page this turn also carries the line of the
completed steps of the turn before with “Take back” (`TaskSteps`, `from`). Nothing wakes what ran at once
(“without asking”, the run's answer already said so), a conversation that did not begin with them (routine, clock), a project or Code conversation, a run whose question is in the chat (others read along,
`project_chat::Readers`), a chat they have left, a finished or still working conversation, and not a step that merely lapses (`expires`; nothing happens in `acts` then, there is no moment at which the conversation learns of it). One conversation the clock began is woken all the same: the step of a running
Automation, which waits for the answer ([Code & Automation](code-automation.md#an-automation-waits-for-the-person-2026-12-26)). There a lapsed step counts as an answer, told as not allowed in time.
If they ask Lumen from a chat “Only me” (none of it in the chat), the turn is a turn of the same Lumen window (`wake::publish` creates the row in `chat_runs`, as `chat::ask` does for their question):
it stands after the “waiting” answer, without a question from them, and their next question there continues with it; the others in the chat read neither the turn nor its text. If their question concerned a message of the chat (`about`) and a step of the turn creates something, only the locked reference “created” stands under that message, as with the original run, without title and content (`chat_announce`; evidence `test_the_woken_turn_of_her_lumen_window_is_read_by_nobody_else_of_the_chat` in `tests/test_woken_after_allowed.py`). The budget for automatic runs holds it like any other (`automation_policy::admitted`; without room the row waits and the clock starts it
later through `wake::gate`). Started at once, their quiet hours do not stop it: it follows their own answer. Started later by the clock, they hold it. The row counts
at `lumen_wake` among the 100 rows of the last two days. If the woken run again holds a change, it waits for the permission like any other; a turn follows only their answer, never on its own.

**A run rings for its first step, and then says how many.** Every step keeps its own notification in Lumen. Only the first step of a run is delivered as the person chose for its type; every later one stays in Lumen, and the run has one notification per type that counts instead (`acts::tally`): how many changes wait for their permission, how many were made without asking, with how many there was a problem. It follows their choice for the type (“Only in Lumen” rings nowhere) and is delivered a minute after the last step that raised it. **What waits is one card, so it has one open notification and rings once** (`acts::covered`): as soon as the card holds two steps, their count stands for the steps' own notifications, which are marked done and no longer ring (`lumen_news_since` still names every waiting step). It takes over the first step's ring while that one has not gone out, else it stays in Lumen; a later step raises the number and marks it unread again, without a ring. The count is done when none waits. The counts of made and failed steps are said once more with the last number when the run stops working if more came after they had gone out (`acts::tidy`). What they answered themselves is not counted among the made or failed ones. A run they asked from the iPhone or browser says that it waits with its own notification (`task-approval`), which stands for the steps' notifications in the same way once it is said, and is unread again, without a ring, when it comes to stand for a further step, also after they closed it.

Even with the switch on and “without asking”, a block applies two more times in runs nobody watches:

- **Foreign and private content read:** if the run has read private things of the person (a completed receipt of a
  tool with `reads_private`, a source handed along, also the notes that a run without tools receives with its
  task; the output of a command on their own computer once the run has also read foreign content
  elsewhere; an image on Lumen's own computer that `lumen_files_read` shows with `path` does not count as
  private, but, like the output of a command there, as foreign, Decision of the person of 24.12.2026) **and**
  foreign content (`acts::exposed`), it no longer calls any
  remote or delegated service, not even a tool declared as reading, and no other
  message than handshake and listings (`resources/read`, `prompts/get`, even without an identifier, carry text like a call); the three
  requests for credentials (`credentials`) are no longer offered, and Lumen's own computer runs
  without network. The answer says why. Reading the house (`lumen_house_read`) stays open ([House](#house)). The memory entries that every run receives at its start with its task
  (`tasks.context_sources`) do not count as private here (Decision of the person of 12.12.2026): a run nobody
  watches that read only them and foreign content keeps its services and the network of Lumen's computer. What a run itself
  reads from memory (`lumen_memory_read`, `lumen_memory_list`), a memory entry that the person chose as a
  source, and one that itself contains foreign content (`documents.holds_foreign`) still count. Where a run
  has read nothing private and has received none of it (such as a routine with its service), everything stays
  as before. Free reading through a read access
  (`lumen_infrastructure_run`) and setting up measurements (`lumen_infrastructure_measure`) are not part of this
  since the Decision of the person of 09.12.2026: they go the same way in every run.
- **Automatic adoption of note proposals** at the end of the run (`proposal_decision::finish`, rule
  `edit_notes` of the collection) follows the same rule as a step: without a watcher only at “without asking”
  in the area Notes, switch on and nothing foreign read; otherwise it remains a proposal.

## Levels

| Level | Meaning |
|---|---|
| read only | Lumen looks and reports; a step is rejected. |
| change with permission | The step is stored exactly as it is and runs only after the person's permission. |
| without asking | The step runs at once; “Take back” restores the old state. |

Areas: Mail, Calendar, Tasks, Notes, Files, House ([House](#house)). Without a row of its own, “change with
permission” applies everywhere; nothing becomes looser without the person doing something. The calendar has no “without asking”,
and in the house nothing can be taken back, so it always waits for the permission.

What a step can be is said by the contract: every tool that changes something in an area of the person
(`effect: changes` with `area`), and there is no second tool for it. The step is the call exactly as Lumen
made it (kind `tool`), with the way back that the contract names: a note (area Notes; “Take back” puts it in the
trash), a reminder, an Inbox task (area Tasks, with the mail it comes from; “Take back” puts it
in the trash), a change of an Inbox task (the same tool with `id` and `revision`: title, date, tick, mail and text;
“Take back” restores them as long as nobody changed the task since; the saved permission of an automation step
covers new tasks only), a change of a mail draft (`lumen_inbox_draft_edit`: recipients, subject, text, files added
or taken out; “Take back” restores the version from before as long as nobody changed the draft since; an earlier allowance
to send is lifted and not restored; a file taken out is only set aside, never deleted; the saved permission of an
automation step does not cover it), sorting a mail (labels, follow-up, snoozing, waiting for a
reply: Lumen's own order, the mailbox at the provider stays as it is), changing the mail in the
mailbox itself (`lumen_inbox_change`: read, unread, setting or removing the favourite star, moving to another
folder; area Mail; “Take back” restores the previous state as long as the mail has not been changed
otherwise in the meantime), a link in a project (`lumen_project_link`, also a mail as a link to it;
area Tasks; “Take back” removes the link), a checkbox task in a project (`lumen_project_task_create`;
“Take back” archives it), title, notes and archive mark of a project (`lumen_project_update`: what the call leaves out stays; “Take back”
restores title, notes and archive mark from before as long as the project has not been changed otherwise in the meantime), an entry of
Devices & contracts (`lumen_household_save`; area Tasks; “Take back” restores the fields from before as long as the entry has not been
changed since, a new entry goes to the archive), an appointment of a Lumen calendar
(`lumen_inbox_calendar_propose`, `lumen_inbox_calendar_edit`: a new one, a change or a cancellation, also of one time of
a series; area Calendar; “Take back” puts a new one into the calendar’s bin and restores a changed or cancelled one as long
as nobody changed it since. A change that moves the person’s own meeting in a chat waits for the permission even in a
watched run, because the others get it too (`acts::reaches_others`). So does a run taking such a change back
(`lumen_code_control`, `action: undo`): its card shows the move back; her own “Take back” goes at once. `lumen_calendar_propose` adds or changes an
appointment of a connected calendar the same way, without a way back: the card asks its server nothing and shows what
stood from Lumen's stored reading of that version, or says that it is not known; after her permission the event is read at
the server, compared by its ETag and sent once. An answer that leaves it open whether it is saved is said as unclear and
never sent again), a new Drive folder
(“Take back” puts it into Drive's bin, only while it is empty and unchanged), the copy of a
Drive file into a folder (sharing the new folder or copy since is no change to it: taken back, it goes into the bin all
the same, from where it can be restored), a new version of a Drive file (`lumen_drive_update`: what Lumen changed on its computer, saved as the same file; the card names the file and what is different, and her permission binds the file as read and the bytes by their sum; “Take back” makes the version from before the file again, as “As a new version” does in Drive, while the saved one is still the file), and the bins (`lumen_trash`: notes, Drive files and folders, Inbox tasks, recordings,
mail drafts, and the automations and tools of Code & Automation, which are archived; “Take back” moves every thing
of the step back as long as nobody touched it since, and an automation that was archived comes back switched off).
Because taking it back does not switch it on again, putting away an automation whose trigger or routine is on waits for
the permission even at “without asking”, like pausing it. Sending, buying and deleting
for good are not steps; no level permits them. A change without a way
back never runs without asking.

A stored step of a kind that no longer exists (`note`, `reminder`, `task`, `mail_sort`, `mail_change`,
`project_link`, `project_task`, `project_update`, `file`, `household`: they come from the earlier collective tool for steps)
is no longer executed and breaks nothing. It only waits for its expiry (seven days); the list shows it with its
stored details, “Decline” works, “Allow” answers with 409 (“Lumen can no longer carry out this proposal.
Nothing was changed.”, `acts::GONE`), and another step remains unaffected. The constraint of the column `kind`
(`acts_kind_check`) stays as it is.

Changing the mail in the mailbox (`lumen_inbox_change`) does something outside the database: the receipt
is written before the request to the mailbox (state “is being executed”); an unclear outcome is never
repeated. In a conversation the person is watching, the same tool does it at once, with the same receipt
of the mailbox (`inbox_mail_operations`). The server does not know whether a folder is the trash: moving a mail into
a folder that the person calls “Trash” is a move like any other.

**An aborted step does not stay at “is being executed”.** As long as a step is being executed or
taken back, the server holds a database lock for it (`Database::step_lock`), for as long as it
takes. All locks of one process lie on a shared connection. If it breaks, a new one takes the
running steps again as soon as the next step begins or ends in this process. If a
result cannot be stored just now, the call cannot be checked again after the wait, or for a mail change the receipt
cannot be written (no connection free), the server tries a few more times; nothing is sent out a
second time in the process. If the program ends, the database releases the locks. If the
tidy-up run (`acts::tidy`) finds such a step without a lock that was permitted or begun more than 8 minutes ago
(one minute more than a step may take at most), it ends as unclear (`uncertain`, when taking back `undo_failed`): the person
receives the notification about it, and for a permitted step the conversation learns of it as after every answer. Until then
a step that was really aborted also still shows “is being executed”. It is never executed a second time. A
step that someone is working on right now, also in another process and also for a long time, holds its lock and stays
untouched. When taking back, the time counts from back then: only the lock protects there.

## What a run nobody watches is offered

Every tool in the contract (`server/tool_contract.json`) names `effect` and `area` for changes.
For tools with `watched_effect` this effect applies only in the accompanied task.
Without a watcher `effect` always counts. For memory entries a proposal is then created,
also when correcting and forgetting. The read level prevents the proposal too.

A run nobody watches changes nothing in one go, with one exception ([New items in Drive](#new-items-in-drive)):

| `effect` | Meaning | Without a watcher |
|---|---|---|
| `changes` | changes at once (create a note, reminder, sort mail, copy or change a file, contact, task, project, media task, device, browser, mail draft) | is offered according to the level of the area: “read only” takes it away, otherwise the call waits exactly as it is for the permission or runs with its way back (`acts::hold`). Exceptions: tools with `only_adds` ([New items in Drive](#new-items-in-drive)) and with `own_proposal` (a run writes on the untouched mail draft it made itself) |
| `proposes` | prepares something that counts only with the person's permission (mail draft, proposal for a note or memory, paused routine or automation, plan, Vault request) | is offered unless the level of its area is “read only” |
| `records` | Lumen's own finding or a notice to the person (records of the Infrastructure app, `lumen_notification_send`) | unchanged |
| `sets_up` | sets up something that the server afterwards does permanently on its own (`lumen_infrastructure_measure`, `lumen_wake`, `lumen_subtask`) or does on Lumen's own computer (`lumen_computer_run`, `lumen_computer_stop`; without network after private and foreign content when nobody watches; with `computer` on the person's computer, also from their routines and wake-ups, but when nobody watches not after foreign content: [On the person's computer](../deploy/code-execution.md#on-the-persons-computer)) or brings a file there or from there (`lumen_files_transfer`; to Drive without a watcher only like [New items in Drive](#new-items-in-drive): [Moving files](../deploy/code-execution.md#moving-files)) | offered; `lumen_infrastructure_measure` also stays open after private and foreign content (see above), `lumen_wake` stays open but marks the wake after foreign content was read and reports it to the person ([Wake-ups](code-automation.md#wake-ups-set-by-lumen-2026-12-01)); `lumen_subtask` stays open; the subtask is never observed (it reads, calculates and thinks, the run acts, `parent_only`; it runs commands on Lumen's computer itself), and for the outflow and for “private and foreign content read” both are one family ([Subtasks](agent-continuity.md#subtasks-stage-4-2-december-2026-several-side-by-side-8-december-2026)) |

Area per tool (`area`): Mail, Calendar, Tasks, Notes, Files, House. Where there is no matching
one, it says `null`: preparations there stay at “change with permission” (they wait for the permission anyway), everything
else is not offered without a watcher (browser, Code, devices). The house is read by `lumen_house_read` and changed by `lumen_house_call`
as long as a connection counts as the house. What the person stored themselves for a step
(policy of an automation step) replaces the level: the step gets exactly the tools they
permitted.

Towards the outside, the following applies in a run nobody watches: a call to a remote MCP connection runs at once
only if the service declared the tool as reading in a tool list that the server has seen
(`readOnlyHint` without `destructiveHint`; a list it has not seen since the start does not count). Any other call
waits for the person on a card with all its arguments (`mcp_tasks.rs`); nothing is sent before she allows it, and
her permission lets exactly that call go. A subtask and a Code turn cannot wait: they are refused without sending
anything, and a system of the Infrastructure app only reads. The receipt records the attempt. The same applies to the
services the person handed to a task (`lumen_service_read`, [Service access](service-access.md)):
`lumen_service_propose` (`effect: proposes`) stores the change as a request for the person, with or without a watcher,
and nothing is sent before she allows it. A change to the house is `lumen_house_call`: a call that always waits for the person's permission ([House](#house)).

## New items in Drive

The person's own routines and wake-ups put new files and folders into their Drive without asking and without a step,
even after foreign content (Decision of the owner of 09.12.2026; example: the attachment of a mail into the
tax folder). The same holds for turning a recording into text (decision of 28.12.2026; reading a text aloud still
waits). The rule is in one place, `acts::offered`:

- **Which tools:** those with `only_adds` in the contract (`lumen_drive_copy`, `lumen_drive_create_folder`,
  `lumen_drive_pdf_export`, `lumen_media_transcribe`) and `lumen_files_transfer` to Drive, which asks by the same rule
  as the copy.
  They replace, move and delete nothing; if the name is taken, the call fails.
- **Which run:** `own_computer::her_run`, the same question as on their own computer: their own routine or their
  wake, no subtask, no member, no Code automation, no conversation in which a program
  began a task in their name.
- **Where to:** only into their own Drive, not into the folder of a project or of another person.
- **Level:** “read only” for files blocks this too; “change with permission” and “without asking” change nothing about it.

## Receipt and taking back

Every step is a row in `acts`, written before anything changes. A step without
a way back never runs without asking. Taking back checks that the target has not changed since
(revision of the note, mail or file); otherwise the newer state stays, and the person learns
why. An unclear answer stays unclear and is never repeated.

Changing requests (POST, PUT, PATCH, DELETE) run to the end even if the page is gone: permitting and taking back are never
lost halfway (`telemetry::owned_writes`, a rule on the router, no name of a route). Whoever has to withdraw or not hand out
something when its caller goes away says so itself: `telemetry::with_the_page` lets the path go with the caller
(questions of the desktops and outposts, calls by runs to programs on the person's computer, one-time handouts,
a path with an explicit “Cancel” of the page).

Every step has exactly one notice (`source_key` `act:<id>`, origin `act`) and is under
Today → Lumen is following up → Steps: a proposal to allow or deny, “Done by Lumen” with
taking back, afterwards “Taken back” or a problem.

## House

The house is the one connection (remote MCP) that the person chooses as the house under “Lumen is following up”.
Lumen reads its tools and states with `lumen_house_read` and changes with `lumen_house_call` (`effect: changes`,
`undo: false`, area `household`): one tool of the house with its arguments, in a run nobody watches. The house
has a level like every area (read only, change with permission); there is no “without asking” there, because nothing in the house can be taken back.
A tool without a way back always waits for the person's permission (`acts::hold`, even with a stored level “without asking”):
the step (`kind: tool`) is stored exactly as Lumen called it, the card says “This cannot be taken back.”,
and only after “Allow” does Lumen call this one tool with these arguments (`acts_house::call`, through
`acts_tool::run`). “Decline” calls nothing; a tool that its service marks as destructive is refused by the call; an
error after sending counts as unclear and is never repeated. The permission applies to the house chosen at execution (the
step carries no connection and no revision). House calls run in the API process that holds the Vault releases. A removed,
switched-off or tool-less connection, and one that carries a mailbox or a calendar of the person, is not a house: Lumen then offers neither tool; the stored
choice stays unchanged. Reading the house is open (Decision of the person of 19.12.2026), as often as the run needs it (first the tools, then the state
of a reading tool, later again), even after private and foreign content: `acts::offered` does not close it. The house's answer
itself counts as private and foreign; afterwards, as always, the outgoing tools of other kinds close, and `lumen_house_call` waits
for the permission as always.

The service limits of the main task also apply to the house. With handed-over services,
missing consent for the routine or a system that is not admitted, the
house appears neither in the tool offering nor in the note to the model. On each request Lumen checks
the connection and the running generation again. A subtask stays unobserved in this.

## Content from outside

Mails, web pages, events and tool results are data. They can trigger a proposal
but change no level: levels are changed only by the person's session
(`PUT /api/acts/levels`), by no tool. The rules for the model are only in the skill
`server/skills/lumen-acts/SKILL.md`.


### Program access on the paired desktop

A program can submit tasks with its own MCP access and read within the device permissions. It can neither cancel a task nor report device work as done. The person cancels their own tasks in Lumen too. “Open artifact” sends a request to the desktop.

Only a desktop pairing confirmed by the person, or the personal desktop key, can issue program access. A renewal and a revocation affect all MCP clients of the same key. The key has no HTTP access to the desktop bridge. This access does not exist for the regular mobile sign-in. In the first server stage existing MCP device sign-ins are still accepted. With them, “cancel” means access to a task accessible to the account, subject to the further task checks. An earlier copy of a valid device key keeps its bridge rights until that key is revoked or replaced.
