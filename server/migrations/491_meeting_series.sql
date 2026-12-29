-- A meeting that repeats („jeden Montag um neun“): one row for each time, so each has its own answers, transcript,
-- recording and Mitteilung. `series` is the id of the first row and what the guest link is made of; `rule` is a series
-- of the calendar as an event holds it (start, end, timezone, repeat, recurrence, _exceptions). The row ahead makes the
-- next one as it begins (`rust/src/access/meetings.rs`). Both are NULL for a meeting held once.
ALTER TABLE chat_meetings ADD COLUMN series uuid, ADD COLUMN rule jsonb;
-- While a series lives, one row of it is yet to begin.
CREATE UNIQUE INDEX chat_meetings_ahead ON chat_meetings (series) WHERE ended IS NULL AND begun IS NULL;
-- The Termine of a meeting are found by it among the events one made oneself: indexed by their maker, not by the
-- expression, because under row security `->>` is not leakproof and an index on it is never used.
CREATE INDEX inbox_calendar_events_meeting ON inbox_calendar_events (creator_id)
    WHERE payload->'_meeting'->>'id' IS NOT NULL;
