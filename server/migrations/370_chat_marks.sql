-- Lumen Chat & Meet: messages somebody marked as belonging together, for everyone in the chat. One mark per message;
-- the same label is one group, across the chats a person reads. Only a new table and one new rule, no stored row
-- changes. Guests have no right here.
CREATE TABLE chat_marks (
    message_id uuid PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    label text NOT NULL CHECK (char_length(label) BETWEEN 1 AND 60),
    added_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX chat_marks_chat ON chat_marks (chat_id);
-- Row security of chat_messages applies inside: whoever may read a message reads its mark. One sets marks in one's
-- own name and takes away only one's own.
ALTER TABLE chat_marks ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_marks_read ON chat_marks FOR SELECT
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
CREATE POLICY chat_marks_add ON chat_marks FOR INSERT
    WITH CHECK (added_by = lumen_uid() AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id
        AND m.chat_id = chat_marks.chat_id AND m.note IS NULL AND m.withdrawn IS NULL));
CREATE POLICY chat_marks_remove ON chat_marks FOR DELETE
    USING (added_by = lumen_uid() AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
GRANT SELECT, INSERT, DELETE ON chat_marks TO lumen_app;
-- What the notes of a project link to is recorded as made into that project (`chat_links::noted`); a link taken out of
-- the notes takes the record along. Only this kind: nothing rests on it (`lumen_chat_taken` names other kinds).
CREATE POLICY chat_links_unlinked ON chat_links FOR DELETE
    USING (how = 'made' AND kind = 'project' AND added_by = lumen_uid());
