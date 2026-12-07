-- Lumen Chat & Meet: reactions, a file or voice message from the sender's own Drive, muting and "arrived".
-- Only additions; the one rule that changes gets wider: a message may now be a file without words.
ALTER TABLE chat_members ADD COLUMN delivered bigint NOT NULL DEFAULT 0;
ALTER TABLE chat_members ADD COLUMN muted boolean NOT NULL DEFAULT false;
GRANT UPDATE (delivered, muted) ON chat_members TO lumen_app;

-- `file` names one file version in the sender's own Drive: {id, name, mime, size}. Whoever may read the message
-- reads those bytes for as long as the file is still there. `voice` are the seconds of a voice message.
ALTER TABLE chat_messages ADD COLUMN file jsonb CHECK (jsonb_typeof(file) = 'object');
ALTER TABLE chat_messages ADD COLUMN voice int CHECK (voice BETWEEN 1 AND 600);
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_voice_file CHECK (voice IS NULL OR file IS NOT NULL);
ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_check;
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_check CHECK (note IS NOT NULL OR body <> '' OR file IS NOT NULL);

CREATE TABLE chat_reactions (
    message_id uuid NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sign text NOT NULL CHECK (sign IN ('👍', '❤️', '😄', '🙏')),
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (message_id, user_id, sign)
);
-- Row security of chat_messages applies inside these: whoever may read a message may read and add its
-- reactions, and takes back only their own.
ALTER TABLE chat_reactions ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_reactions_read ON chat_reactions FOR SELECT
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
CREATE POLICY chat_reactions_add ON chat_reactions FOR INSERT
    WITH CHECK (user_id = lumen_uid() AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id AND m.note IS NULL));
CREATE POLICY chat_reactions_remove ON chat_reactions FOR DELETE
    USING (user_id = lumen_uid() AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id));
GRANT SELECT, INSERT, DELETE ON chat_reactions TO lumen_app;
