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
Overflow resets the view instead of replaying an unbounded history. Authorization
is rechecked in a short transaction every second, with an idle comment every
15 seconds and no database connection retained while sleeping. Publication locks
prevent skipping an earlier uncommitted event; stale batches under backpressure
are rechecked. This remains one database poll per active foreground client per
second; shared wakeups would be needed for substantially higher concurrency.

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

Desktop app sessions use `/api/desktop/events/stream` with the same opaque, current-resource filter. Each endpoint rejects the other device class and browser sessions. Desktop capabilities are restricted to the bound app by authentication. Inbox sync and notification mutations publish account-owned invalidations. Native desktop session verification remains on its two-second security budget.
