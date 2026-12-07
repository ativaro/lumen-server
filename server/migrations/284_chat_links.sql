-- Lumen Chat & Meet: a message, or a group, points at a thing of another Lumen app. Only the reference is stored:
-- the thing stays where it is, every reader sees it with their own rights, and a link gives nobody any. Only
-- additions; the one rule that changes gets wider: a message may now be references without words.
ALTER TABLE chat_messages ADD COLUMN links smallint NOT NULL DEFAULT 0 CHECK (links BETWEEN 0 AND 10);
ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_check;
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_check
    CHECK (note IS NOT NULL OR body <> '' OR file IS NOT NULL OR links > 0);

-- `how`: sent with a message, made from a message, or the project a group belongs to (no message).
CREATE TABLE chat_links (
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id uuid REFERENCES chat_messages(id) ON DELETE CASCADE,
    how text NOT NULL CHECK (how IN ('shared', 'made', 'group')),
    kind text NOT NULL CHECK (kind IN ('note', 'file', 'folder', 'project', 'project_task', 'inbox_task', 'event')),
    resource_id uuid NOT NULL,
    -- The place among the references of one message.
    position smallint NOT NULL DEFAULT 0,
    added_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((how = 'group') = (message_id IS NULL)),
    CHECK (how <> 'group' OR kind = 'project'),
    UNIQUE (message_id, how, kind, resource_id)
);
CREATE UNIQUE INDEX chat_links_group ON chat_links (chat_id) WHERE how = 'group';
CREATE INDEX chat_links_chat ON chat_links (chat_id);
CREATE INDEX chat_links_resource ON chat_links (kind, resource_id);

-- Whoever may read the message (row security of chat_messages applies inside) reads its references. Only the
-- sender attaches to a message, whoever reads it may record what they made from it, and only who manages a group
-- sets or removes its project.
ALTER TABLE chat_links ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_links_read ON chat_links FOR SELECT
    USING (lumen_chat_since(chat_id) IS NOT NULL
        AND (message_id IS NULL OR EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id)));
CREATE POLICY chat_links_add ON chat_links FOR INSERT
    WITH CHECK (added_by = lumen_uid() AND CASE WHEN how = 'group' THEN lumen_chat_admin(chat_id)
        ELSE EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id AND m.chat_id = chat_links.chat_id
            AND m.note IS NULL AND (how = 'made' OR m.sender_id = lumen_uid())) END);
CREATE POLICY chat_links_remove ON chat_links FOR DELETE USING (how = 'group' AND lumen_chat_admin(chat_id));
GRANT SELECT, INSERT, DELETE ON chat_links TO lumen_app;
