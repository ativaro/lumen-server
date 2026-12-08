-- Lumen Chat & Meet: a message pinned in its chat, for everyone there. Only a new table.
-- (A column on chat_messages would let any member's UPDATE rule reach the words of others.)
CREATE TABLE chat_pins (
    message_id uuid PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE,
    created timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- Row security of chat_messages applies inside these: whoever may read a message may pin it and take the pin away.
ALTER TABLE chat_pins ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_pins_read ON chat_pins FOR SELECT
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
CREATE POLICY chat_pins_add ON chat_pins FOR INSERT
    WITH CHECK (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id
        AND m.note IS NULL AND m.withdrawn IS NULL));
CREATE POLICY chat_pins_remove ON chat_pins FOR DELETE
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
GRANT SELECT, INSERT, DELETE ON chat_pins TO lumen_app;
