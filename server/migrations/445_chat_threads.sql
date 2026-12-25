-- Lumen Chat: in a group a message can be answered in its thread. `thread` is the number (`seq`) of the thread's first
-- message, without a foreign key, as `chat_runs.about` has none. The database sets it, whoever writes: what the writer
-- puts there only says that she asks for the thread (any value). A plain answer stays in the chat, except that what
-- answers a message of a thread stays in that thread. No right changes it later. Only additions: what was written
-- before stays without a thread and reads as it did.
ALTER TABLE chat_messages ADD COLUMN thread bigint;
CREATE INDEX chat_messages_thread ON chat_messages (chat_id, thread) WHERE thread IS NOT NULL;

-- Runs as the writer: an answer to a message she cannot read is refused before (`chat::quotable`).
CREATE FUNCTION lumen_chat_thread() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 NEW.thread := (SELECT coalesce(m.thread, CASE WHEN NEW.thread IS NOT NULL THEN m.seq END) FROM public.chat_messages m
   JOIN public.chats c ON c.id = m.chat_id AND c.kind = 'group'
   WHERE m.id = NEW.reply_to AND m.chat_id = NEW.chat_id AND m.note IS NULL);
 RETURN NEW;
END $$;
CREATE TRIGGER chat_messages_thread BEFORE INSERT ON chat_messages FOR EACH ROW EXECUTE FUNCTION lumen_chat_thread();
