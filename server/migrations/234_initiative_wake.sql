-- Vorhaben, Schritt 2: a mail of a sender of the Vorhaben wakes it (matched in the Wachdienst's look,
-- no second mail fetch), at most daily_limit model runs a day. Only new columns with defaults; no
-- existing value is rewritten.
ALTER TABLE initiative_work
 -- Addresses (name@host) or domains (host) whose mail wakes it, lower case; Lumen sets them, the person changes them.
 ADD COLUMN senders text[] NOT NULL DEFAULT '{}' CHECK(cardinality(senders)<=20),
 ADD COLUMN daily_limit smallint NOT NULL DEFAULT 4 CHECK(daily_limit BETWEEN 1 AND 8),
 -- The newest stored message the look already matched against the senders.
 ADD COLUMN mail_seen timestamptz NOT NULL DEFAULT now(),
 -- Why the pending wake is due: a mail of a sender, or the person's answer (then quiet time does not hold it).
 ADD COLUMN wake_reason text NOT NULL DEFAULT '' CHECK(wake_reason IN ('','mail','answer')),
 -- What woke it and what the daily limit held, for its history: [{"at","kind":"mail"|"limit",...}], the newest 50.
 ADD COLUMN wakes jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(wakes)='array');
