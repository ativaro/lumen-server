-- „Ich komme“ or „Ich komme nicht“ to a meeting set for a time, one per person of its chat. Everyone in the chat sees
-- the answers; only the own one is written. It goes with the meeting and with the membership. A move takes them all
-- away, which only the server does (`access/meetings.rs`).
CREATE TABLE meeting_answers (
    meeting_id uuid NOT NULL REFERENCES chat_meetings(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL,
    user_id uuid NOT NULL,
    coming boolean NOT NULL,
    answered timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (meeting_id, user_id),
    FOREIGN KEY (chat_id, user_id) REFERENCES chat_members(chat_id, user_id) ON DELETE CASCADE
);
CREATE INDEX meeting_answers_member ON meeting_answers (chat_id, user_id);
ALTER TABLE meeting_answers ENABLE ROW LEVEL SECURITY;
CREATE POLICY meeting_answers_read ON meeting_answers FOR SELECT USING (lumen_chat_since(chat_id) IS NOT NULL);
CREATE POLICY meeting_answers_add ON meeting_answers FOR INSERT WITH CHECK (user_id = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL
    AND EXISTS (SELECT 1 FROM chat_meetings m WHERE m.id = meeting_id AND m.chat_id = meeting_answers.chat_id));
CREATE POLICY meeting_answers_change ON meeting_answers FOR UPDATE USING (user_id = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL);
GRANT SELECT, INSERT, UPDATE (coming, answered) ON meeting_answers TO lumen_app;
