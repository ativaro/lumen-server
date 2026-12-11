-- „Nur Mail von …“: a routine or a wake on mail.received may name pieces of the sender line; mail that matches none
-- of them starts nothing (no model run, no place of the budget). Additive: no row changes, an empty list is no filter,
-- every saved routine and wake starts as before.
ALTER TABLE routines ADD COLUMN senders text[] NOT NULL DEFAULT '{}';
