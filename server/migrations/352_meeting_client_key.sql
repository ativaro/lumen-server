-- A meeting set again after a lost answer is the one already there, known by its maker's key, like a message (282).
ALTER TABLE chat_meetings ADD COLUMN client_key uuid;
ALTER TABLE chat_meetings ADD UNIQUE (chat_id, created_by, client_key);
