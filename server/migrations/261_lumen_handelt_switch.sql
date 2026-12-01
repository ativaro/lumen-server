-- Lumen handelt: the one switch of acting on its own. „Ohne Rückfrage“ holds for an area only
-- while the person has switched this on; without it every area is at most „mit Ja ändern“. It
-- replaces the Wachdienst as that switch (its routine is gone) and starts off for every account,
-- so no run nobody watches changes anything without a yes unless the person chooses it. A
-- column of the existing per-person row: no other stored field means this.
ALTER TABLE action_levels ADD COLUMN autonomous boolean NOT NULL DEFAULT false;
