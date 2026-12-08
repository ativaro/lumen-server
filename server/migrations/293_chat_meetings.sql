-- Lumen Chat & Meet: a meeting belongs to a chat, begins at once or at a set time. Whoever is in the chat sees it and
-- may join; whoever invited, or manages the group, ends it and renews the guest link. Sound, picture and screen go
-- through the LiveKit server the installation runs itself (rust/src/livekit.rs); nothing of them is stored. Only a
-- new table.
CREATE TABLE chat_meetings (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    created_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT '' CHECK (char_length(title) <= 120),
    -- The time it is set for; NULL for one that began at once.
    starts timestamptz,
    -- The number of the guest link that counts. The link itself is not stored: the server derives it.
    link integer NOT NULL DEFAULT 1,
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended timestamptz
);
CREATE INDEX chat_meetings_open ON chat_meetings (chat_id) WHERE ended IS NULL;

ALTER TABLE chat_meetings ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_meetings_read ON chat_meetings FOR SELECT USING (lumen_chat_since(chat_id) IS NOT NULL);
CREATE POLICY chat_meetings_add ON chat_meetings FOR INSERT
    WITH CHECK (created_by = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL);
-- A direct chat has nobody who manages it: there only the one who invited.
CREATE POLICY chat_meetings_change ON chat_meetings FOR UPDATE
    USING (lumen_chat_since(chat_id) IS NOT NULL AND (created_by = lumen_uid()
        OR (lumen_chat_admin(chat_id) AND EXISTS (SELECT 1 FROM chats c WHERE c.id = chat_id AND c.kind = 'group'))));

-- Ending is the server's own step (it also settles everyone's Mitteilung), so only the link number may change here.
GRANT SELECT, INSERT, UPDATE (link) ON chat_meetings TO lumen_app;
