-- „Wenn in einem Chat geschrieben wird“: a routine or a wake on chat.message watches one chat and may be narrowed
-- to the name of the writer (`senders`, as for mail) and to words in the message (`words`). The server writes the
-- event chat.message only for those who watch the chat (chat_message in access/share.rs), so a chat nobody watches
-- costs one index probe. Additive: no row changes, an empty list is no narrowing, every saved routine and wake
-- starts as before. A chat that is gone takes the routines that watched it.
ALTER TABLE routines ADD COLUMN chat_id uuid REFERENCES chats(id) ON DELETE CASCADE;
ALTER TABLE routines ADD COLUMN words text[] NOT NULL DEFAULT '{}';
CREATE INDEX routines_chat ON routines (chat_id) WHERE chat_id IS NOT NULL AND ended IS NULL;
