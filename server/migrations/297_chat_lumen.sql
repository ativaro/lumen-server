-- Lumen at the table: a run a person asks for from a chat. With `message_id` her question stands in the chat and
-- the run reaches only what the others there may see (rust/src/project_chat.rs, `Readers`); without it („Nur ich“)
-- only she reads anything of it. A message Lumen wrote and its sender allowed is marked. Nothing is rewritten.
CREATE TABLE chat_runs (
    task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    -- Without a reference: a run stays bound to its chat also once that chat is gone.
    chat_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message_id uuid,
    created timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX chat_runs_chat ON chat_runs (chat_id, user_id, created);

ALTER TABLE chat_runs ENABLE ROW LEVEL SECURITY;
-- Her own rows, also once she has left the chat: what a run is bound to never becomes unknown to it.
CREATE POLICY chat_runs_read ON chat_runs FOR SELECT USING (user_id = lumen_uid());
CREATE POLICY chat_runs_add ON chat_runs FOR INSERT
    WITH CHECK (user_id = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL);
GRANT SELECT, INSERT ON chat_runs TO lumen_app;

ALTER TABLE chat_messages ADD COLUMN lumen boolean NOT NULL DEFAULT false;
