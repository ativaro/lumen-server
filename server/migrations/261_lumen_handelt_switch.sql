-- Lumen handelt: the one switch of acting on its own. „Ohne Rückfrage“ holds for an area only
-- while the person has switched this on; without it every area is at most „mit Ja ändern“. It
-- replaces the Wachdienst as that switch (its routine is gone) and starts off for every account,
-- so no run nobody watches changes anything without a yes unless the person chooses it. A
-- column of the existing per-person row: no other stored field means this.
ALTER TABLE action_levels ADD COLUMN autonomous boolean NOT NULL DEFAULT false;

-- Who started a task and whether that person watches it run. `watched` is false unless the person
-- herself started the task in a signed-in session and sees it run (a message in a conversation over
-- the web, the desktop application or the phone): a routine, a schedule, an event, a webhook, a
-- threshold, a paired device without a person, a project's schedule start unwatched. `initiator_id`
-- names that person; it differs from `actor_id` where a member asks in someone's shared Bestand and the
-- run works with the owner's rights. Existing tasks read as unwatched and without an initiator, the safe
-- way round; no row is rewritten.
ALTER TABLE tasks ADD COLUMN watched boolean NOT NULL DEFAULT false;
ALTER TABLE tasks ADD COLUMN initiator_id uuid;
