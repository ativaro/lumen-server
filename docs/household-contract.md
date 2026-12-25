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
Archiving keeps receipts and data. MCP reads and writes only
with an explicitly released separate household capability; for new
file links the artifact right is additionally needed. No direct
deletion through the model. Visible source links follow the same file rights.

Deadlines appear in the app with date and lead time. Optionally the user sets up,
through the existing routines, a daily deadline check: own time zone,
quiet time, pause and delivery through the existing notification path. No silently
activated reminders, no automatic mail. A check run is an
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
