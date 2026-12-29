# Household on the web

Devices, contracts and your own events of the account, without project or area selection.
Structured fields: title, provider, reference or serial number, start, deadline,
reminder lead time, notes and selected immutable Files versions.
No automatic reading in of private files or messages. An entry is
no cancellation, payment or calendar share.

Existing resource rights and RLS, revision check when editing and archiving,
ID-based repeatable creation. New entries arise personally; existing
IDs keep their historical ACL assignment. The existing limit of 500 active
entries per internal storage binding remains.
Archiving keeps receipts and data. No direct
deletion through the model. Visible source links follow the same file rights.

**In a run.** `lumen_household_list` reads the entries (`archived` for the archive) and
`lumen_household_save` adds or changes one, with the rights of the person; on a phone or
computer only with its household capability. A save names only what changes: what is left
out stays, `null` or an empty value takes it away. It is a change of the area Tasks
(`acts::hold`): after others' words, or where nobody watches and the level asks for it, it
waits for the person's permission; “Take back” restores the fields from before as long as
the entry was not changed since, and a new entry goes to the archive. Reading counts by
content (`reads_foreign: "content"`), entry by entry. An entry is the person's when it is hers
alone, every word in it (title, provider, reference, notes) is from her or from a run that had
read nothing foreign up to then, it was not made from another's chat message, and the receipts
it names are hers. A save that takes a message's words over names it (`from_message`) and
records it in the same transaction. A receipt is not hers, among other things, while someone
else may edit it (a share on it or on a folder above), or once a run that had read foreign
content renamed it, her permission included. An entry is foreign once someone else wrote into
it (also after the share ended), a program writing it directly, or a run that had read foreign
content, her permission included; that mark stays (`household.holds_foreign`, migration 464).
What a run saves counts by what that run has read, also where a program started it. Entries
from before count as hers. Reading her own
entries holds nothing back; a page with one foreign entry counts as foreign. A shared
entry keeps the rights of its project: readers cannot save it. On a phone or computer an
entry with receipts is only saved with the artifacts capability as well.

A paired program reads with `lumen_household_entries`, only with the household capability;
saving outside a task is refused like every change.

Deadlines appear in the app with date and lead time.

**A date tells of itself**, without a model and without a routine: an entry with a deadline
brings one reminder notification on the day `remind_days` before it, by the calendar of the
owner's time zone (notification settings) and after the quiet time. Where nothing was told on that
day (it had passed when the entry was saved or when the update came, or the server did not run), the
notification comes on the date itself. A date that has passed is not caught up, also not after an
update. On the day the server was put back from a backup no date reminds, since the backup
knows neither what was told nor what was ticked off since. A changed date reminds anew; an archived
entry never.
Personal Inbox tasks with a due date do the same on the day itself (done and thrown away ones
not); no Inbox account or setting is needed. Project tasks keep their own reminder.

For a look that judges, the user sets up, through the existing routines, a daily deadline check: own time zone,
quiet time, pause and delivery through the existing notification path. No routine is
set up silently, no automatic mail. A check run is an
ordinary routine run: it sees what the runs before answered
(`lumen_routine_history`) and reports a deadline only if it is new
(`lumen_notification_send`); the server compares no answers. Selected
deadlines count as data and need no language or keyword recognition.

Acceptance: UI, API and MCP end to end; readers and foreign users, device revocation, foreign receipts,
competing change, date and repeated check run, empty result, archive,
DE/EN as well as 390/768/1440 px. No personal contract data for acceptance.

With shared conversation results, non-matching private entries and
receipt metadata are excluded before pagination; a private hit does not block
the whole permitted list. The web app stays account-wide. See
[Account contract and technical transitions](account-resources.md).
