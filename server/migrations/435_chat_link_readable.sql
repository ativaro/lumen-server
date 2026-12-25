-- Lumen Chat & Meet: what somebody sends into a chat can be read there. `readable` is the sender's word for one
-- reference of a message of theirs: who reads the message may read the thing in the chat, with the sender's right,
-- which `chat_links.rs` asks for again at every read. It gives nobody a right to the thing. Only additions: what was
-- sent before stays as it was (locked) until its sender says so.
ALTER TABLE chat_links ADD COLUMN readable boolean NOT NULL DEFAULT false CHECK (NOT readable OR how = 'shared');

-- Only the sender, only on a message of their own that still stands, and nothing but this column.
CREATE POLICY chat_links_lend ON chat_links FOR UPDATE
    USING (how = 'shared' AND added_by = lumen_uid() AND EXISTS (SELECT 1 FROM chat_messages m
        WHERE m.id = message_id AND m.sender_id = lumen_uid() AND m.withdrawn IS NULL))
    WITH CHECK (how = 'shared' AND added_by = lumen_uid());
GRANT UPDATE (readable) ON chat_links TO lumen_app;
