-- Lumen Chat & Meet: the sender changes or takes back an own message, and a message of a group names people.
-- Only additions; the rules that change get wider.
ALTER TABLE chat_messages ADD COLUMN edited timestamptz;
ALTER TABLE chat_messages ADD COLUMN withdrawn timestamptz;
-- Whom the words name with "@Name", worked out by the server.
ALTER TABLE chat_messages ADD COLUMN mentions uuid[] NOT NULL DEFAULT '{}';
ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_check;
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_check
    CHECK (note IS NOT NULL OR body <> '' OR file IS NOT NULL OR links > 0 OR withdrawn IS NOT NULL);
-- A message taken back keeps its place and nothing of what it said.
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_withdrawn
    CHECK (withdrawn IS NULL OR (body = '' AND file IS NULL AND voice IS NULL AND links = 0
        AND reply_to IS NULL AND mentions = '{}'));

-- Only the sender, as long as they can read it, and never again once it is taken back.
CREATE POLICY chat_messages_change ON chat_messages FOR UPDATE
    USING (sender_id = lumen_uid() AND note IS NULL AND withdrawn IS NULL AND seq > lumen_chat_since(chat_id))
    WITH CHECK (sender_id = lumen_uid() AND note IS NULL);
GRANT UPDATE (body, file, voice, links, reply_to, mentions, edited, withdrawn) ON chat_messages TO lumen_app;

-- With a message go its references and the signs others put on it.
CREATE POLICY chat_links_withdraw ON chat_links FOR DELETE
    USING (how = 'shared' AND EXISTS (SELECT 1 FROM chat_messages m
        WHERE m.id = message_id AND m.sender_id = lumen_uid() AND m.withdrawn IS NOT NULL));
DROP POLICY chat_reactions_remove ON chat_reactions;
CREATE POLICY chat_reactions_remove ON chat_reactions FOR DELETE
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id
        AND (user_id = lumen_uid() OR (m.sender_id = lumen_uid() AND m.withdrawn IS NOT NULL))));
