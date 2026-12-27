-- „Archiviert“: each person puts a chat away for herself, as with „Stumm“. Nothing is deleted and nobody else learns
-- of it. A new message brings the chat back; one she muted only when the message names her, as does a change that
-- names her for the first time. The version before knows nothing of it and writes messages as ever, so this works for
-- what it writes too.
ALTER TABLE chat_members ADD COLUMN archived boolean NOT NULL DEFAULT false;
GRANT UPDATE (archived) ON chat_members TO lumen_app;

CREATE FUNCTION lumen_chat_surface() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE public.chat_members SET archived = false
    WHERE chat_id = NEW.chat_id AND archived AND CASE WHEN TG_OP = 'INSERT' THEN NOT muted OR user_id = ANY(NEW.mentions)
        ELSE user_id = ANY(NEW.mentions) AND user_id <> ALL(OLD.mentions) END;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION lumen_chat_surface() FROM PUBLIC;
CREATE TRIGGER chat_messages_surface AFTER INSERT ON chat_messages
    FOR EACH ROW WHEN (NEW.note IS NULL) EXECUTE FUNCTION lumen_chat_surface();
CREATE TRIGGER chat_messages_surface_named AFTER UPDATE OF mentions ON chat_messages
    FOR EACH ROW WHEN (NOT NEW.mentions <@ OLD.mentions) EXECUTE FUNCTION lumen_chat_surface();
