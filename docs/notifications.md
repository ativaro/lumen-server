# Lumen Notification

## Usage

The bell sits in the existing right desktop panel next to the system controls.
It opens the compact center; **Show all** opens the full window.
Also available in **Lumen Apps** and **Settings → Lumen Notification**.
In the server, the bell opens the same functional view for your own server notifications.

All, Needs you, Later and History filter the cards. Read, one hour later,
Now, Close and Restore change only the notification state. Open leads
to the existing object or to its functional view. It does not approve a task.
KDE cards keep the actions provided by the source application.
Desktop cards can be sorted by app. **Discuss with Lumen** opens,
on the desktop, a draft with the explicitly chosen notification (source, title,
text). Only Send transmits it to the configured AI provider. Existing
conversations or drafts are kept; if needed, another window opens.

## Technical path

The QML/Python modules for the panel, KDE and the local queue named below
are in the associated Lumen Desktop repository. This server repository
contains the API, database, delivery and server-side action resolution.

- Plasma `org.kde.notificationmanager.Notifications` provides history and original
  actions inside the Plasma process. KDE stays the notification receiver and provides
  the shared quiet/sound rules; Lumen draws the popup. No additional D-Bus daemon.
  A shared QML owner prevents duplicate popups with several panels.
  Only the KDE notification applet is removed from the tray; a private
  restore file is written before that. Settings and uninstallation
  restore the previously present applets.
- `NotificationHost.qml` connects these transient KDE cards to the local
  Python inbox. Only the right control widget loads this adapter.
- `lumen_notifications.py` stores its own cards in a private SQLite file
  under `$XDG_STATE_HOME/lumen/notifications.sqlite3` (0600, default ~/.local/state).
  Stable IDs from account/source/event and monotonic revisions prevent duplicates.
- `notification_sync.py` hangs on the existing server connector. Two pages of
  100 notifications each per pass limit the work. Regular re-reading
  takes into account status changes and notifications that were not yet due earlier.
- PostgreSQL migration 066 extends the existing notifications table.
  `/api/notifications` and `/bridge/notifications` share the same authorization,
  RLS and state operations. The user ID comes exclusively from sign-in/pairing.
  The current device permission check is retained for every operation.
- A local queue survives offline phases. State changes use revisions;
  a parallel foreign state yields 409, is reloaded and visibly explained.
  A newer local action during a response is kept. Legacy bridge
  and delivery receipts stay compatible; acknowledging does not mean read.

## Privacy and actions

KDE/browser/Discord content is not automatically synchronized or sent to
the AI. MCP does not list it either. The explicit Discuss action passes
only the selected card locally via D-Bus to Lumen, without notification text in shell commands
or process arguments. A subsequent Send gives this draft to the AI provider.
Your own Lumen content is untrusted data; text is shown without HTML/remote images.
Lumen's own popup previews contain only the source and a general note, no
private titles. Third-party apps supply their own text, which appears only locally.
Actions allow only existing interop references, fixed Lumen apps
or validated task IDs of the currently connected server. The notification text cannot
execute any shell commands or free URLs. A change of account hides foreign bindings.
Source rules: popup and center, center only, muted. KDE controls sound and manual DND.
Lumen additionally suppresses popups when a Steam/GameMode game or
Gamescope is detected and while the screen is locked. Fullscreen/mirroring rules stay
in effect. Game detection uses the existing local hardware helper,
every five seconds; it does not change the stored manual quiet mode.
Notifications collected in the meantime are not delivered as popups afterwards.
Game quiet and Lumen popups can be switched off in the notification settings.

## Tools and sources

Native and server MCP: `lumen_notifications_list`, `lumen_notification_state`,
`lumen_notification_remind` (for the server names see the respective tool catalog).
`lumen_notifications_list` returns the newest notifications first, 100 per page;
`next` as `after` pages to older ones.
Server MCP and the server assistant also support
`snoozed_until` in `lumen_notification_state`: an ISO-8601 point in time with time zone for “Later”, `"now"` for “Now”;
leaving it out keeps the previous state. Use the same point in time for
repeats. The current revision, user binding and device permission remain required.
Desktop additionally: `lumen_notification_settings` reads `native_popups` and
`quiet_games`; `lumen_notification_configure` changes only explicitly given
boolean options through the same settings as the UI. Changes require
the existing MCP action approval. `native_popups=false` restores KDE popups,
it does not mute notifications. Manual DND stays unchanged. No
automatic Plasma restart is triggered.
Reminders require an unambiguous point in time with time zone and a stable
repeat key; at most one year in advance. Native reminders are
triggered by the running panel, missed ones at the next start. Server reminders
stay in the existing database; no additional scheduler service.

Project results open the existing project reference. Drive/Knowledge report
sync errors or conflicts; Vault reports backup results/errors; the updater reports completion.
Watchdog stays with the existing KDE path with its previous recovery actions.
Success states of repeated backups and sync findings update the respective card.

## Check on 07.10.2026

- Complete server tests: 213 passed, 13 skipped depending on the environment.
- Native regressions: 87 passed; then a targeted retention/queue check
  added, all five notification tests passed. QML suite: 20 passed.
- Browser on the actually running server: read, archive, restore,
  Later/Now, search, German/English, 320/768/1440 pixels without horizontal overflow.
- Installed desktop modules: two temporary profiles, two paired devices and
  shared web status over HTTPS with an own trusted CA checked.
  No token in the source code. The earlier live script ran against the Python server and
  has been removed since R26; signed-in checks run with the synthetic
  simulator account through the operator's release check paths.
- Real KDE model: older notification, replace, real notify-send action and close;
  `x-lumen-id` proven in HintsRole (own popups create no second card).
- Installed native files hashed, API and worker 132 each and web 227 files
  checked against the frozen candidate. Synthetic accounts and probe applets removed.

### Addendum: Lumen popups and game quiet

- Entire QML suite: 23 passed; finally six targeted notification QML checks
  including action click, without taking focus and exactly one popup owner.
  Native notification/MCP/project actions: 30 passed.
- Installed interface: exactly one Lumen popup, original action triggered through to the notify-send source
  and the real popup view checked as a screenshot. Plasma restarted once,
  because the removed KDE applet at first kept running its previous presenter.
- Simulated Steam process: no popups during the game, no catch-up flood afterwards,
  the next notification exactly once again; the stored manual DND point in time unchanged.
  This does not replace a real game/lock screen test.

## Limits and open acceptance

KDE history follows the running Plasma session; inline reply fields are missing.
The native view reads at most 500 cards. Local archived cards are removed
30 days after archiving. Server copies and open decisions are
not deleted automatically; a long-term server-side history cleanup
is still pending. Web loads in pages of 100 and updates the first page every 30 seconds.

Functional notifications open the matching app; Drive conflicts, for example, are handled there.
Real error/success cases of every source, lock screen,
fresh installation/uninstallation and a separate small VM remain open acceptances.
They are not a hardware or everyday approval replaced by unit tests or two profiles.

## Historical local rollback path of 07.10.2026

Files and panel configuration backed up before installation under
`~/.local/state/lumen/notification-release-20261007/`.
Server candidate/original Compose override under `.runtime/notification-release/`.
Before the migration, PostgreSQL was backed up directly into the existing encrypted restic repository
(tag `lumen-notification-before-066`); no plaintext copy of the DB.
Migration 066 is additive. No sign-in data or personal data in Git.

Popup extension: backups and hash manifest under
`~/.local/state/lumen/notification-popup-release-20261007/`; tray restoration under
`~/.local/state/lumen/notification-trays.json`. When an already loaded
KDE presenter is switched, a Plasma restart may be needed; in the checked user state it was done.

### MCP follow-up on 07.10.2026

25 native tests and 214 server tests passed, 13 environment-dependent ones skipped.
The previous test database had a contradictory migration state;
full run in a new test database that was removed afterwards. Withdrawal of rights,
foreign user, old revision, identical repeat and time zone checked.
Installed desktop MCP reads real UI options and saves unchanged values;
active OpenCode MCP connection reconnected. Live server over trusted
HTTPS and a real MCP client: schema, Later, retry, Now and shared web state.
Two installed client profiles additionally checked; synthetic account removed.
API/worker: `lumen-server-notification-mcp:bf49ed7bd51c`, 132 source hashes each identical.
Rollback path: `.runtime/notification-mcp/compose.override.before.yaml`; native originals
under `~/.local/state/lumen/notification-mcp-1791384251334154662/`. No push.

## Shared communication inbox (23.10.2026)

Server, desktop and mobile distinguish result, question, decision,
suggestion and problem; general notifications and reminders are kept.
Read is independent of Done. A change of state does not end a task
and does not execute a service action. Decisions need the concrete approval;
results can be opened, questions answered and problems investigated.
With unchanged content, the same incident card stays silent. A relevant change
updates this card and opens it again. No card is created per tool call.

`rust/src/notifications.rs` owns the model, revision-bound states and the
existing bridge/MCP interfaces. `notification_actions.py` continues answers
through `jobs.submit` in the original conversation. A repeat key
prevents duplicate answers. The selected notification is treated as content;
opening it or preparing a draft does not yet send a request to a model.

Service approvals use only the existing `service_access` operations:
the preview shows service, concrete method/path, cleaned content and validity.
Only an explicit confirmation executes exactly this one request. Owner,
device capabilities, service revision, unlocking, expiry and task generation are
checked afresh. Unclear write outcomes are shown as a problem and are not
repeated automatically. No notification can execute a free URL or shell action.
The reference allows only known domains and UUIDs. The return path checks the respective
original access rights again. Deleted or withdrawn content yields a
visible error; a notification does not widen an approval.

`GET /api/notifications/feed` filters and searches all of your own notifications on the
server, with stable time/ID cursors and pages of 100 entries. The previous
ID pages remain for older clients. The desktop bridge also takes over
changed content of older cards and does not overwrite pending local clicks.
Done/reopen are synchronized revision-bound, like reading. An older
server without this state is shown as such, without storing a false
completion. KDE third-party notifications and their actions stay strictly local.

`notification_delivery.py` uses the existing push infrastructure: per notification type
only Lumen, promptly or daily summary, plus time zone and the one quiet time. During it
notifications, push and Inbox hints wait until it ends; scheduled routines and events
run at their time, only their notification waits. Exception: a wake set by Lumen itself
(`lumen_wake`) does not start in the quiet time, but after it; an external event for it waits until then. A question from a connected service
([When a service asks back](remote-mcp.md#when-a-service-asks-back)), by contrast, appears in the list immediately, because work is waiting for the answer; only its push waits. The default is only Lumen; what is for the person themselves goes, without a choice of their own for the type, promptly to phone and switched-on browsers:
a chat message directly to them or with @ (`docs/apps.md`) and whatever comes of a question from the iPhone or from a browser with Web Push (below). Without stored delivery settings, UTC applies; the web interface then stores the browser's time zone once
(`web/src/sync-preferences.tsx`), so that times in notifications (“Open until …”) read the same as in the header, and never touches stored settings. Existing proactive push approvals are kept until an explicit
new delivery choice replaces them. The old and new ways of setting this do not
contradict each other. A later activation does not send out the whole history. Identical digest windows
are combined; read, done, archived, snoozed and expired
notifications are checked again immediately before delivery.

Push additionally needs a current device approval, session binding and an explicit
OS/app registration. It contains the sentence “New notifications are waiting for you” or, where a question or
a permission is waiting for the person, “Lumen has a question for you.”, the number of
unread notifications for the app's icon (the same count as `/api/notifications/count`,
equal for all devices of a person, 0 clears the icon), the notification ID and the public
server origin, no private title and no content. Only for a notification about a
chat message or a meeting does a name appear instead of the sentence: the name of the chat (group) or of the other person (one-to-one conversation), for
a meeting the person who started or scheduled it (“… is calling” for a one-to-one call), and once its
set time has come the group or the other person again (“… has started”), never the meeting's title; the
chat name is the one the chat has now. Message text, preview and file names never go to Apple,
names in the hint text are cut to at most 60 characters. In the digest and after a chat that the person
has left, the fixed sentence appears again. The call to an iPhone with a VoIP identifier (PushKit)
and the Vault push carry no number. Mobile opens a
notification only on the already paired matching server and reloads it with authentication.
Every hint, including that of the Vault, comes with the default sound (`sound: default`); whether it
rings is decided by the iPhone's notification settings.
Vault push keeps its additional Vault capability and its own approvals.

The fields of the three types of push:

- **Hint about a notification:** `aps.alert`, `aps.sound`, `aps.badge`, `lumen_notification_id`, `lumen_origin`.
  If the call is still ringing, `aps.category` = `lumen_ring` (“Accept”, “Later”). If the hint names a
  chat message with a name and the phone has the right to the chat, `aps.category` = `lumen_chat` (“Reply”) and
  `lumen_chat` is the identifier of the chat.
- **Call** (PushKit, instead of the hint, without `aps`): `meeting` and `chat` (identifiers), `caller` (name of the
  calling person), `title` (group name or `null` for a one-to-one call), `seconds` (remaining ringing time),
  `lumen_notification_id`, `lumen_origin`. If the call does not go through, the hint follows immediately.
- **Vault:** `aps.alert` (fixed sentence), `aps.sound` and the identifier of the request as `lumen_vault_unlock_request`
  or `lumen_vault_use_request`.

In addition, Apple sees the delivery headers: the expiry time and, for hints, an identifier for replacing
(`apns-collapse-id`) with the number of the notification or the identifier of the request.
### Browser (Web Push)

A browser is another recipient of the same dispatch (`push_background.rs`): the same quiet time, the same
muting, the same check for “read” immediately before sending. It only becomes a recipient when the person switches it on
themselves (Settings → “Notifications and quiet hours”, block “This browser” above “Delivery and quiet time”, or
once through the strip in Chat & Meet). Loading the page never asks for permission.

- **Subscription** (`web_push.rs`, migration 436): one per signed-in browser session, address and keys
  encrypted. It ends with the session (sign-out, lock, account recovery), not already with its expiry
  after seven days. An address belongs to one person: if someone else signs in in the same browser, it is deleted when
  the page loads. Only `GET/PUT/DELETE /api/web-push` with a browser session. “Switch off in all browsers”
  appears in every browser as soon as one of their browsers is switched on; not in the iPhone app.
- **Dispatch:** one message per browser, encrypted for it (RFC 8291), proof with the server's own key pair
  (RFC 8292, created at first use, stored encrypted). When switching on, a
  probe goes out immediately; the subscription stays only if the push service accepts it. 404/410 delete it, 429, 5xx and network errors
  leave it alone for a while, 400/403 likewise, without deleting.
- **The address comes from the browser** and is foreign input: only HTTPS on port 443, only public addresses,
  fixed connection, no redirects. The server keeps one connection per push service; it resolves the name again after five
  minutes and after every failure. For this it needs outgoing HTTPS to the push services of the
  browser vendors; it does not need APNs.
- **Nobody waits for a push service:** the phones get their hints at the pace of the dispatch, the browsers in
  separate tasks alongside, at most 16 messages at once per service. No database connection is held
  while sending; someone who signs out at exactly that moment may still get the one message. If a page of
  due notifications is full, the dispatch reads on immediately.
- **Content:** the same sentence as on the phone (chat name or sender, never the text), plus target and replacement name.
  The push service sees only encrypted data, time and time to live. The size is the same for every message
  (padded to 1024 bytes), and the replacement name (`Topic`) is a checksum with this browser's secret,
  not a number. The message also contains the number of the notification and, for a call, the two buttons.
- **Display** (`web/public/sw.js`): if the window the person is currently in shows exactly this chat or this conversation,
  nothing appears; for a call, any such window is enough, Lumen rings there itself. Safari always displays.
  The sign-in form and a tab that does not respond do not count. A click takes a signed-in open window
  to the target without reloading, otherwise it opens one. Where the browser shows
  buttons, “Accept” goes straight into the room of a one-to-one call while it is ringing, and to the entrance in
  a group. In a group, “Later” stops the ringing without opening a window. In a one-to-one chat, “Decline” also
  tells the caller that you declined. While a call rings, the worker listens for account events until
  the server's remaining ringing time expires. Answering or declining on another device closes the ringing
  notification. One that rang out unread is replaced, silently and without buttons, by “Missed call from …”
  for a one-to-one call, or by its own words without buttons otherwise, and stays unread in Lumen.
- **Open tab** (`web-push.tsx`, `notifications.tsx`): it removes what has been read, done and archived from the
  screen, replaces an expired ring in the same way if the worker was suspended, and puts the number of unread ones
  in front of the tab title, also in the background.
- A fully closed browser on a computer only reports at its next start.
- **iPhone and iPad** (iOS 16.4) have Web Push only for Lumen on the Home Screen; in a Safari tab the block says
  so. A subscription made on an iPhone (its `User-Agent`, noted in the sealed subscription) is left out of a
  notification that Lumen's app on a phone takes or is still owed, so the iPhone does not say it twice. Without APNs
  no phone is a recipient, and where Apple says an app's token is gone the app took nothing: then the web app
  notifies. This goes by the person, not the device: a second iPhone without the app then hears nothing from the web
  app either. An iPad calls itself a Mac and is not told apart, so with the app on the same iPad both notify (the
  block says so there); leaving iPads out as well would silence them where the app is only on the iPhone.

If a browser fails, the notification stays open only if no device has accepted it yet; no phone
rings a second time because of it. A call is also attempted on a browser that is currently being left alone,
and again every five seconds on 429, 5xx or network errors, as long as it is ringing.

Desktop continues to respect KDE DND, lock screen, games, fullscreen, mirroring and
source rules. Delivery and quiet time in the server concern the additional hints on phone and browser.

**The answer reports back where the question was asked.** At the end of a run (`taskexec.rs`,
`answered`; also at the end of a code contribution), in the same transaction as the answer,
an ordinary notification of type `result` is created (“The answer is in the conversation.”, title =
task title, reference to the task, key `task-result:{id}`) if the person set the task
(`assistant`, `tasks.asked`) from a device that can receive hints
(`lumen_mobile_notification_recipients`) or in a browser in whose session Web Push was switched on
(`task_create::mark` notes this at creation as `engine_trace.asked_browser`; the task carries no device). There is no additional notification
for wakes, routines, subtasks, silent runs and for a run that itself reported something with
`lumen_notification_send`, as long as nothing is waiting for their permission. The exception is the wake after their permission
(`wake::allowed`): if the question from the phone was waiting for them, the report with which Lumen then
continues belongs to the same question. It reaches the same phone in the same way, even if they
granted permission elsewhere and even across further permissions. For this, the task of the report carries
the phone as `engine_trace.asked_on`; it gets neither the device nor its rights. If the question came from a
browser, the same applies with `engine_trace.asked_browser`. If nothing could be reported where they asked (browser without
notifications, computer without push) and the question went to their devices with “Also to your devices”, the
report also goes to these devices (`engine_trace.asked_browser`).

**Where the question was asked.** If the question comes from the iPhone or from a browser with Web Push switched on, the result should
reach the person even if app or tab are closed (`notification_delivery::publish_run`): the answer, the waiting for
their permission (`decision`), the failure (`problem`) and what the run itself reports with `lumen_notification_send`
go out promptly where they have chosen nothing for the type; what is reported is not proactive there, and the
switch for proactive hints does not hold it back. Their quiet time still applies, the hint never carries the answer.
It goes only to the kind of device on which they asked (`notification_delivery::devices`, the one rule
for “where to”): from the browser to their browsers, from the iPhone to their iPhones. If they have chosen a delivery for the type,
and for all other notifications, it goes to all their devices. The exception is what waits for their permission: asked from the
iPhone, it goes only to their iPhones, even with a choice of their own. An iPhone loses nothing through a question from the
browser: if “Also to your devices” is on or they have chosen a delivery for the type, it reports, in addition
to the browser, the waiting notification and the report after the permission. A browser window that already shows the run
does not take this notification away from it as long as it is still to go out.

If the run that has come to a stop is already in front of them, the notification counts as read and nothing (more) goes out
(`notifications::shown`): on the iPhone, if exactly this phone fetches it (conversation, task or chat); in the
browser, if a visible window on “Conversations”, “Chat & Meet” or in the task list fetches it (`X-Lumen-Visible`, set in
`web/src/api.ts`). A tab in the background or another device does not count. For this, the prompt push for
answer, permission and failure waits five seconds. Tapping the push opens the task's conversation through `lumen_notification_id`
or the target address.

**What is waiting is said once.** If a run for their question from the iPhone or browser holds steps for their permission,
it sends, instead of the answer, its one waiting notification (`task-approval`, type `decision`: “The task is waiting
for your permission”), even if it has already reported something itself; if it fails or a restart interrupts it, it carries this title and
the error (they can still allow what it prepared, a message of that run too). Their choice for “Decisions” applies to it. With “Decisions” only in Lumen nothing would reach a
device: where their choice for “Results” does, such a run also reports that the answer is there (`task-result`), unless it
has already reported itself, so they hear it once. The notification per step stays in Lumen, even if
they have chosen something for this type: the same question rings only once. With the last decided or withdrawn step, the
waiting notification is done and is no longer delivered, unless the run itself is still waiting
(confirmation, service request, plan): then it is done as soon as they have allowed the last thing
it waits for, or else when the run continues and no step is open anymore. An infrastructure plan that
such a run is waiting for also reports as `task-approval`.

**What is no longer waiting, the clock cleans up** (`acts::tidy`, in the cleanup run `service_calls::lapse`). No path that
ends a run or a step has to think about the notifications itself: if a step expires or the server
ends a waiting run from outside (subtask without a main run, switched-off routine, aborted
code run, withdrawn right), the waiting notification is done with it, as is the notification of every step that
is no longer open. If the run has received what it was itself waiting for while a step is still waiting,
the waiting notification no longer names the finished request but the task, without being delivered
again (for a question from the iPhone, as soon as the run has ended; then it reports as usual).

New assistant/MCP function `lumen_notification_send`: desired background results,
needed questions, suggestions and problems. Decisions are created only from
a real pending action. The assistant may neither invent an approval
nor repeat normal conversation answers or individual tool steps as notifications.
Native MCP action approvals remain required. Native notifications can be created through the
existing paired server tool selection with their server task context.
Internal assistant notifications check the active task including generation,
lease, app provenance and current device approvals in the same write transaction;
they use no browser read cookie as proof of execution. The notification path
is Lumen's own inbox. Phone push additionally needs the registration
of the iPhone and matching delivery rules; a created notification does not confirm a display.
The tool reports `eligible_mobile_devices` and `eligible_browsers` without device identifiers, addresses or push tokens.
Zero in both means that currently neither an entitled phone is registered for push nor a browser
is switched on;
`push_pending` is only the noted delivery, not a confirmation of receipt.
`delivery_mode` states how this hint is really delivered (`inbox`, `immediate`
or `digest`), and is the same information as `push_mode` of the stored hint (migration 270;
older rows without push are still `immediate`, there `push_pending` tells the truth). For a
hint that nobody asked for (a run without a viewer), where the person has not chosen a
rule of their own for the type, the switch “Also to your devices” applies; the tool does not change the setting
itself.

Ownership and rights go through `data_owner`; migration 145 keeps owners, data
and rights. The native CLI parser also still carries the old
`--open-page workplace` value; the notification change does not use it.
