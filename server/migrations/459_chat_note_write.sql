-- Lumen Chat & Meet: writing a note together. `writable` is the sender's word for one note of a message of theirs:
-- who reads the message may change its text, with the sender's right, which `chat_links.rs` asks for again at every
-- save. It includes `readable`. Only an addition: nothing sent before can be written.
ALTER TABLE chat_links ADD COLUMN writable boolean NOT NULL DEFAULT false
    CHECK (NOT writable OR (readable AND kind = 'note' AND how = 'shared'));
GRANT UPDATE (writable) ON chat_links TO lumen_app;
-- Writing ends with reading, whoever ends it: also a server from before this column, which knows nothing of it.
CREATE FUNCTION lumen_chat_link_write() RETURNS trigger LANGUAGE plpgsql SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT NEW.readable THEN NEW.writable := false; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER chat_link_write BEFORE UPDATE ON chat_links FOR EACH ROW EXECUTE FUNCTION lumen_chat_link_write();

-- A change Lumen was allowed to make for a person in a chat is told apart from hers (`chat_note.rs`).
ALTER TABLE note_versions ADD COLUMN by_lumen boolean NOT NULL DEFAULT false;
-- For what typing pauses leave between the listed versions: it goes after 30 days (`notes::thin_versions`).
CREATE INDEX note_versions_written ON note_versions(updated) WHERE writer IS NOT NULL;

-- As in 457, and a version Lumen wrote for its writer says so.
CREATE OR REPLACE FUNCTION lumen_note_version() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE save jsonb := nullif(current_setting('lumen.save', true), '')::jsonb;
BEGIN
 IF NEW.kind!='note' THEN RETURN NEW; END IF;
 IF TG_OP='UPDATE' AND OLD.kind='note' AND NOT OLD.deleted AND
    (NEW.deleted OR (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated,holds_foreign)
   VALUES(OLD.id,OLD.revision,OLD.title,OLD.body,OLD.note_assets,OLD.updated,OLD.holds_foreign)
   ON CONFLICT DO NOTHING;
 END IF;
 IF NOT NEW.deleted AND (TG_OP='INSERT' OR OLD.deleted OR
    (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  IF save->>'document' IS DISTINCT FROM NEW.id::text THEN save := NULL; END IF;
  INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated,holds_foreign,writer,operation_id,fingerprint,by_lumen)
   VALUES(NEW.id,NEW.revision,NEW.title,NEW.body,NEW.note_assets,NEW.updated,NEW.holds_foreign,
          (save->>'writer')::uuid,(save->>'operation')::uuid,save->>'fingerprint',
          coalesce((save->>'lumen')::boolean,false))
   ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
