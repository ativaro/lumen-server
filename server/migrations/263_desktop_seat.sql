-- The second key of a paired desktop application: the person's own conversation there. A desktop is paired
-- with a device token that every program on the computer may hold (an MCP client, the local engine); a task
-- sent with it is a paired device without a person and unwatched (`tasks.watched`). When the person pairs
-- or re-pairs in the browser, the desktop can ask for one more key, which only its conversation sends. Only
-- its hash is stored, like the device token's; NULL means the desktop has none (an older application, or a
-- pairing without it). It is written once, where the pairing is confirmed, and replaced or cleared by every
-- re-pairing; no stored row is rewritten.
ALTER TABLE devices ADD COLUMN seat_hash text;
CREATE UNIQUE INDEX devices_seat_hash ON devices(seat_hash) WHERE seat_hash IS NOT NULL;
