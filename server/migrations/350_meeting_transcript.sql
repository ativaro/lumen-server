-- The transcript of a meeting (Lumen Chat & Meet): switched on in the room; what is said is recognized on this server
-- and kept as text lines of the chat, no sound is kept. A meeting that ended leaves a note in the chat. Additive: two
-- columns, one table, one more kind of note; no row changes.
ALTER TABLE chat_meetings ADD COLUMN script boolean NOT NULL DEFAULT false;
-- When the transcript was last switched; NULL for a meeting where it was never on.
ALTER TABLE chat_meetings ADD COLUMN script_switched timestamptz;

-- One thing said. The number is drawn from that of the chat messages, so that lines and messages have one order, and
-- whoever joined the chat later reads neither from before. The server writes the lines itself.
CREATE TABLE meeting_lines (
    seq bigint PRIMARY KEY DEFAULT nextval('chat_messages_seq_seq'),
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    meeting_id uuid NOT NULL REFERENCES chat_meetings(id) ON DELETE CASCADE,
    -- The account that spoke, NULL for a guest.
    user_id uuid REFERENCES users(id) ON DELETE CASCADE,
    speaker text NOT NULL CHECK (char_length(speaker) BETWEEN 1 AND 200),
    said timestamptz NOT NULL,
    words text NOT NULL CHECK (char_length(words) BETWEEN 1 AND 4000)
);
CREATE INDEX meeting_lines_chat ON meeting_lines (chat_id, seq);
CREATE INDEX meeting_lines_meeting ON meeting_lines (meeting_id, said);

ALTER TABLE meeting_lines ENABLE ROW LEVEL SECURITY;
CREATE POLICY meeting_lines_read ON meeting_lines FOR SELECT USING (seq > lumen_chat_since(chat_id));
GRANT SELECT ON meeting_lines TO lumen_app;

ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_note_check;
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_note_check
    CHECK (note IN ('created', 'added', 'removed', 'left', 'renamed', 'pictured', 'admin', 'meeting'));
