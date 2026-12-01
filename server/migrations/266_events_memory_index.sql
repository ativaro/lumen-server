-- The device sync and its completion ask for the newest memory event of an owner
-- (max(id) WHERE payload->>'kind'='memory'). payload->>'kind' is not leakproof, so under row security
-- PostgreSQL walked events_pkey backwards and evaluated the visible-row policies of every event until it met
-- a memory event: 14,113 rows discarded for 8 memory events on Prod, 4 to 5 seconds. The sync holds the row
-- of the device meanwhile, so a second request of the same device timed out on that lock (55P03, 503).
-- A partial index holds only the memory events: the newest one is its last entry.
-- Additive: no row changes. CREATE INDEX (not CONCURRENTLY: the migrations run in one transaction) blocks
-- writes to events while it is built, a few milliseconds for the 41,256 rows on Prod.
CREATE INDEX events_memory ON events (id) WHERE payload->>'kind'='memory';
