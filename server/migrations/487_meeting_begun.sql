-- A meeting set for a time comes to it: the server then tells everyone in its chat (rust/src/chat_meetings.rs) and
-- notes here when, so that it tells once. NULL until then. The server's own step, like `ended` (migration 293).
ALTER TABLE chat_meetings ADD COLUMN begun timestamptz;
-- What was set for a time that has passed by the update is not called together after it.
UPDATE chat_meetings SET begun = starts WHERE starts <= clock_timestamp();
CREATE INDEX chat_meetings_begins ON chat_meetings (starts) WHERE ended IS NULL AND begun IS NULL;
