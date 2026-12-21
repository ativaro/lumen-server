# Lumen Mobile foreground events

`GET /api/mobile/events/stream?after=N` is an SSE endpoint for existing authenticated
mobile-device sessions. `Last-Event-ID` is also accepted; the greatest supplied
nonnegative Int64 cursor wins. No credentials belong in the URL. Existing browser
events remain unchanged. TLS, session/device grants and current object ACLs apply.

Frames contain only metadata, never event payloads, note text or credentials:

- `ready`: current granted `areas` and supplied `cursor`.
- `invalidate`, with SSE ID: `id`, `kind`, `area`, optional UUID `resource_id`.
- `cursor`, with SSE ID: advance past filtered rows without exposing their data.
- `reset`, with SSE ID: current `id`, granted `areas`, reason `initial`, `future`,
  `gap` or `scope`. Clients reconcile the affected areas; only `scope` requires
  clearing previously authorized views/caches.
- `permissions`: stop data transfers, clear private previews, revalidate grants
  and reconnect. `revoked`: discard the session. Both close the stream.

Replay is bounded to 200 rows and duplicate resource invalidations are coalesced.
Overflow resets the view instead of replaying an unbounded history.

The browser, mobile and desktop streams read when PostgreSQL announces new events
or a change of access (sessions, device rights, accounts, project members, Drive
shares, and a move or restore in Drive; migration 287), through one listening
connection per server process, and at least every 15 seconds. Authorization is
rechecked in a short transaction with each of these reads; no database connection
is retained while a stream sleeps. A lost notification only delays: without the
listener a stream looks every second.
A notification of new events also names the accounts they can concern
(migration 306), where nobody else may read them: personal events other than
files and folders. Only those accounts' streams read at once; the others take
them in at their next look. Project and Drive events name nobody and wake all.
When a stream reads, a restrictive row policy (migration 323) skips other
accounts' private events before the role lookups. Both project destinations
and all file and folder events still reach the existing access checks.
Any new way of sharing an event must also be covered by this filter.
The notification is not sent by the writer's own commit: a commit that notifies holds
PostgreSQL's one notification lock until its log flush is done, and with seventy people
the commits with events waited for each other. The triggers leave their hint in an
unlogged table (migration 307), visible with the commit and not before, and one sender per
API process (`hints.rs`) notifies what is there every 20 ms in a transaction that writes no
log, so the commits do not wait for each other. The hint is the notification as it was: the
same channel and the same text. A hint lost with the sender or a crash only costs time.
Event ids are taken before commit, so a notification names the lowest new id and
a stream that already sent a higher one reads back to it, sending nothing twice;
the SSE ID never moves backwards. Publication locks prevent skipping an earlier
uncommitted event; stale batches under backpressure are rechecked.
What a read without a result has examined is not examined again: other people's
events are gone through once, not at every announcement. A late commit, a change
of access or a lost notification reads from further back. An older event that
becomes visible only later without such a change of access is not sent after the
fact. The newest visible id is looked up when a stream starts and for a reset.

Build 17 coalesces reloads, refreshes the visible view on foreground return and
retains periodic fallback for older/disconnected servers and event coverage gaps.
Notifications, Code and Vault do not gain complete event coverage. Current answer
updates fetch the current task rather than all earlier conversation messages;
this is not bytewise text streaming. This foreground transport itself does not
provide APNs/background delivery. Separate optional push is now implemented in
[notification delivery](notifications.md#gemeinsamer-kommunikationseingang-23102026)
and [Vault requests](vault-mobile-unlock.md); it requires explicit grants and
registration and does not provide background file synchronization.

See [photo validators](mobile-photo-cache.md). Downloads reuse the existing
authenticated Range/If-Range endpoint; this change adds no public file URLs,
dependencies or database migration. Account ownership (`data_owner`) and
resource permissions remain unchanged.

Desktop app sessions use `/api/desktop/events/stream` with the same opaque, current-resource filter. The paired computer itself
follows the same stream at `/bridge/events/stream?after=N` with its device token and the right `notifications`; after an
event it reads `/bridge/notifications` once. Each endpoint rejects the other device classes and browser sessions. Desktop capabilities are restricted to the bound app by authentication. Inbox sync and notification mutations publish account-owned invalidations. Native desktop session verification remains on its two-second security budget.
