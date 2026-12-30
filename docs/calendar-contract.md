# Calendar in Lumen Inbox

## Native private and shared calendars

Lumen calendars have their own appointments and explicit shares per calendar.
Only signed-in Lumen users of the same server can be invited.
“View” permits reading; “Edit” additionally permits changing appointments. Only
acceptance makes appointments visible. Only the owner manages shares;
revocation, leaving and hiding are checked immediately on new accesses.
No other project or device permissions are granted by this.

Day, week, month and agenda use the same Panorama building blocks. Calendar choice,
colours and view are stored personally. Appointments support IANA
time zones, all-day and multi-day entries as well as daily, weekly, monthly
and yearly series. Single occurrence, following appointments and whole series
have explicit editing paths and revisioned taking back. Native
deletions go into a restorable trash.

Reminders allow1–43200 minutes of lead time,0 means off. Existing Lumen
notifications, quiet time and the personal push opt-in remain decisive.
Changed or deleted appointments and withdrawn rights trigger no old notices.
Historical notifications are not rewritten for this.

A chat meeting scheduled for a time creates an appointment in every chat member's own calendar
(`_meeting` in the payload, output as `meeting`, reminder one minute before; see Meetings in `apps.md`).
It is an ordinary appointment and can be changed and deleted; cancelling the meeting moves it to the trash.

Participants alone send nothing. ICS preview and invitation drafts use
existing contacts and Inbox and keep original UID, organiser and sequence.
Sending happens only after your own release of the concrete message;
appointment revision and rights are checked again immediately before sending.
Simple single and series import supports1900–2099; complex ICS exceptions
remain the original and are not converted lossily.

Import by hand reads what Outlook and Google write. A zone name of their own that comes
with its `VTIMEZONE` puts a single appointment into the person's zone at the same moment,
a series only if both zones show the same time for a year. `WKST`, `UNTIL` as the last
moment a time may begin and `BYMONTHDAY` on the day the series begins are understood;
more than 100 invitees are cut, the person's own addresses first. Of two files about one
appointment the newer one has the higher `SEQUENCE`, then the later `DTSTAMP`; the
person's reminder stays. A cancellation of the whole series moves the appointment to the
calendar's trash, even if single times were changed here or the file names moved times
beside the series; a later part split off here with "this and following" is an appointment
of its own and stays. A file about a single time of a series, and any other file with
`EXDATE` or several events, is refused with a sentence that says why.

A mail text taken over is a copy and visible in a shared calendar.
The private reference to the original mail stays with the creator. A Notes or project link
to the calendar gives others no calendar rights. Conversations and back-references
distinguish the whole series from the original occurrence_key of one occurrence.
Calendar search and free times read the fully selected, currently
authorised calendars; inaccessible or missing data is not free time.

## Connected calendars

Native, Google, Microsoft and CalDAV calendars appear in the same overview.
Setup under Accounts → Connect a calendar.

Microsoft uses the existing OAuth flow with its own calendar permission and
separate encrypted tokens. A mail permission is not enough; a matching
server-side OAuth registration and an enabled provider API are prerequisites.
The user confirms additional permissions themselves.

### Google Calendar through a connection of your own

Lumen has no sign-in of its own for Google Calendar and does not call Google's REST interface.
Under Accounts → Connect a calendar, “Connect Google account” creates a
remote MCP connection to `https://calendarmcp.googleapis.com/mcp/v1self` and the sign-in with
Google ([Known services](remote-mcp.md#known-services)); an existing connection can still
be chosen there. `v1self` is Google's address for programs that ask themselves: Lumen
asks her where it has to (its own card, or the check before her own saving), Google does not ask a second time. Required are
`list_calendars`, `list_events`, `get_event`, `create_event` and `update_event`; if
one is missing, Lumen says so when connecting. Connections from Lumen Vault and programs on your
own computer do not work. The calendar account stores only which connection it uses.
Tasks get no Google tools from such a connection, not even through the house:
they use Lumen's calendar tools.

Google counts every call. Lumen reads the list of calendars when connecting, on
“Sync” and otherwise once a day, a time range at most every five minutes
as long as someone or a routine is looking at it. If the sign-in ends, Lumen says so once;
“Sign in again” leads to the connection. After writing, guests receive no mail.

An account of the earlier Google sign-in stays stored but is no longer read:
the person hears once that Google is now connected differently. The calendar is connected anew with
the same Google account and the old entry is then removed; colours, visibility and routines of the old entry
do not carry over.

Provider roles, current account state and observed ETags limit changes.
Non-series, non-invited appointment: her own saving makes an immutable before/after
preview that she checks, then a conditional save; Lumen's tool writes as described below. Unchanged content and
unknown original fields are kept at the provider. Conflicts and unclear
answers are not retried blindly. Provider series, invitations and non-restorable
deletions remain in the original calendar; the interface
offers no false write action for them.

### CalDAV connection

Scope: private account, find existing calendars, show a limited time span,
new appointments and changes of single appointments. The same
private Inbox device scope for reading MCP tools; changing needs a run ([acts](acts.md)).
No automatic change or taking into memory.

- HTTPS with an approved host and port, a fixed resolved IP and a valid certificate.
  Credentials in the existing separate service key, bound to account and owner.
  No redirects, foreign origins, plaintext or TLS bypasses, unlimited XML answers.
- URL, user and app password; choose existing calendars. The existing
  mail target management receives CalDAV, no further administrator rights system.
- Calendar discovery through current-user-principal/calendar-home-set and PROPFIND.
  REPORT with a time limit and server-side series expansion; at most 90 days and
  500 occurrences. HTML and content stay text, external resources are not loaded.
- Her own saving as an immutable preview in the private account with explicit browser
  confirmation; Lumen's tool like every other change. PUT with If-Match, new creation with If-None-Match. An unclear send state
  is never retried automatically. Reject foreign URLs and resources.
- Adopt the desktop rule: edit existing series and invitations in the original
  calendar; a single change must not silently discard recurrence rules,
  alarm data or unknown original fields.
- No recurrence or time zone parsers of our own: icalendar for ICS; the CalDAV server
  expands series. Limited DAV requests over the existing HTTPS limits,
  defusedxml for XML. Pin packages exactly, update hashes, licences and SBOM.

Acceptance paths: a real TLS DAV test server (discovery, display, write condition, conflict),
foreign user and admin, revocation, URL and XML attacks, Unicode, time zones and series,
parallel release and abort, DE/EN and mobile browser operation.

References: [CalDAV RFC 4791](https://www.rfc-editor.org/rfc/rfc4791.html),
[Principal discovery RFC 5397](https://www.rfc-editor.org/rfc/rfc5397.html),
[icalendar BSD-2-Clause](https://github.com/collective/icalendar/blob/v7.3.0/LICENSE.rst).

## Personal presentation

`GET/PATCH /api/inbox/preferences/calendar` stores view, visible calendar IDs and semantic colour choice privately in the existing Inbox settings record. `visible:null` means automatic initial selection, `[]` deliberately no calendars. PATCH changes only the fields passed; colours are merged one by one, `null` removes a colour wish. Stored IDs grant no rights; reading and changing still checks current calendar shares. The route belongs to the shared Inbox contract for browser, desktop and mobile.

Day, week, month and agenda use the same appointments and date helpers. All-day end dates stay exclusive; occurrences get their identity on the interface from calendar, appointment ID and start. Time grids use local display with a visible time zone, resolve overlaps through columns and show dense groups fully expandable. At small widths the week selection is kept, the grid shows one day.

Appointment editing uses compare-and-swap. An exact identical repeat of a PUT is confirmed only at exactly the immediately following revision; further or differing changes yield409. Taking back is also revisioned and overwrites no change made in between. Grid and form use the same save path; your own unsaved texts stay in the editor on errors. Series appointments are not changed by drag and drop until the series scope is explicitly chosen.

## Structured series

`repeat` supports none/daily/weekly/monthly/yearly. `recurrence` contains interval1–366, weekly weekdays0–6 (Monday0), count1–10000 or an inclusive until date. The installed dateutil generates the rules; local times that do not exist are excluded before the COUNT counting. Month ends and leap days remain calendar rules. The output carries occurrence_key (original time in UTC or all-day date), series_sequence and, if applicable, series_remaining. Ambiguous local times use the first occurrence, times read unchanged keep their actual offset.

The explicit input marker `local_time:true` allows the shared editor local times without offset in the given IANA time zone; it is not stored. Invalid local times are rejected. Without the marker the offset is still mandatory. `timezone` in the appointment fetch determines the display limits. Answers paginate on complete series entries, at most1000 occurrences and4MiB per page; if a single series does not fit, the time range must become smaller.

Rule source: [dateutil RRULE](https://dateutil.readthedocs.io/en/stable/rrule.html), [RFC5545](https://www.rfc-editor.org/rfc/rfc5545).

## Series exceptions and taking back

`PATCH /api/calendar/local/{calendar}/events/{event}/occurrence`: operation_id, revision, original occurrence (UTC time or all-day date), scope one/following, action save/cancel/reset and on save a complete EventBody. Single occurrences get no recurrence of their own. Following series need a new event ID; the shared editor takes over series_remaining. Rule changes of the whole series still use PUT.

Exceptions lie, limited, in the existing event payload; library rules remain decisive. When splitting or changing rules they are assigned by their original position in the series and keep their explicitly changed content and time. If the new rule cannot take in an exception completely,409 without changes. Cancelled single exceptions keep stored content; cancelled following series are kept as their own trashed records. The original series and its private source remain; another creator takes over no private mail ID. series_parent refers to the common originating series.

`POST .../events/{event}/undo` with operation_id/revision takes back only your own last change, checks both revisions for splits and changes both parts in the same transaction. An exact repeat of the same change or of taking it back is idempotent. Following series are hidden restorably when a change is taken back. Internal receipts limited to the last take-back are never output and not copied recursively into one another. Browser, native Inbox sessions, mobile and calendar reading tools keep the same contract.

## Cache and background sync

Metadata and active time ranges are synced by existing workers, also without
an open browser. Private external copies are encrypted and bound to user, account,
revision, time range and time zone, limited to12 time ranges and32MiB per user.
Known account or fetch errors prevent output as current state. The interface
marks the provider state. A fresh free-time check reads the source again.

The volatile UI cache applies only to the signed-in user, at most12 ranges and
16MiB,30seconds without an unchanged authoritative native stamp. Neighbouring
time ranges are prepared to a limited extent; existing month data covers day and week.
Withdrawal or sign-out invalidates copies; no persistent browser storage without asking.

## Regular Lumen tools

Server and MCP discover calendars through lumen_inbox_calendars and read actual
occurrences with lumen_inbox_calendar_events. lumen_inbox_calendar_search and
lumen_inbox_calendar_availability use the same search and free-time contracts.
Private calendar tools need the existing Inbox scope on mobile too.
The skill lumen-inbox documents parameters, current rights and original references.

lumen_inbox_calendar_propose adds new native appointments; without a time zone it takes
the person's own. lumen_inbox_calendar_edit checks the current ID and revision and receives
only what changes (not named stays, null or empty removes). It can also cancel an
event, and change or cancel one time of a series, named by its occurrence_key; the whole
series only explicitly. "This and following" stays in the shared editor. A change that
changes nothing is refused. Both go the way of every other change ([acts](acts.md)): at once
while the person watches and nothing of others was read, else as a card she allows, which
takes seven days and can be taken back afterwards. The card names the calendar and, for a
cancellation in a shared one, says that the event is gone for the others too. A cancelled
event lies in the calendar trash and can be restored.

Only the organizer can reschedule a future chat meeting by moving the original single,
timed appointment to a future time. The card and the editor show when the meeting
will move, and a call that moves it waits for her permission also in a watched run.
Its chat card, guest link and calendar reminders follow the new time. Other
members' copies follow only if they are still single, timed appointments at the previous
meeting start and outside the trash. When you move a meeting or take back the move,
the shared start time changes and each person keeps their own duration.
Deleting or restoring an appointment, changing it to a series or an all-day event,
cancelling one occurrence or choosing a past start changes the calendar alone.
Cancel the meeting in Chat.

Connected calendars offer what the app offers there: lumen_calendar_propose adds an event, or
changes a single one with its original path and ETag; no cancelling and no series. It goes the same
way ([acts](acts.md)) without a way back: at once while the person watches and nothing of others was
read, else as a card she allows. A calendar that is only to look at gets none. The card asks the
calendar's server nothing: for a change it shows what stood from the stored reading that holds
the version the change names, kept with the step, and says so where none does. The call's receipt
stands before anything is sent; the event is read at the server, compared by its ETag and written
once. A changed event, a refusal and a failure before the write change nothing and say so; only a
lost answer, a time-out or a server error after the write is reported as unclear, and nothing is
sent again. No model tool confirms its own change or manages calendar shares.

An appointment is added once, also where the request is made again after an unclear outcome
(tried again, followed up or handed on). Lumen then reads the calendar first and writes only where
it holds no more events with that title, place, start and end than were added before; another place
is another appointment. Where the one that is there lacks the description asked for, that is
refused and said, and nothing is changed. Every such attempt also gives the appointment the same
name (CalDAV path and UID, Microsoft `transactionId`), so the calendar's server knows it too. Where
it may have known the name, Lumen reads once more and says what stands there; where nothing stands
there as asked, the earlier one was changed since or is not shown yet: Lumen says so and writes
nothing more. Microsoft answers alike whether it added the event or already had it, so there Lumen
asks to look in the calendar before another try. The next request reads again before it adds one
under a new name. Google's service takes no name from the caller, so there the reading alone
decides. Once it was added, the same appointment asked for again is a new one.

## Optional offline

“Save period offline” deliberately selects the calendars and
times currently visible. Existing Inbox encryption, quota and volatile key lifetime
are reused. Read copies are valid for seven days, your own drafts are kept;
only read copies are displaced when the quota demands it. A copy is no
proof of current rights or availability and no backup.

The offline Inbox shows the stored agenda and your own appointment drafts. Transferring
checks sign-in, today's write rights and original revision or provider ETag. A draft for a
Lumen calendar is saved there; one for a connected calendar becomes a personal proposal that
she reviews. Unclear answers keep the same identifier, your own texts and blank lines are
preserved. No invitation sending, no conflict overwriting and no plaintext fallback. Series
changes stay online with explicit scope.

Browser function and stored public interface are to be distinguished from an actual
fresh offline restart of a native app. New real Google and
Microsoft consents and physical push are separate acceptance steps;
source tests do not replace these. The respective installation state is in the
associated delivery record, the steps in tasks/calendar-gap.md.
