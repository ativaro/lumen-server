-- A note version remembers who wrote it and under which save identifier: a save that comes again after a lost answer
-- is written once (`document_write.rs`). Only new columns; no row is rewritten.
ALTER TABLE note_versions ADD COLUMN writer uuid, ADD COLUMN operation_id uuid, ADD COLUMN fingerprint text;

-- As in 318, and the new version takes the save named for this document in this transaction (`lumen.save`).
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
  INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated,holds_foreign,writer,operation_id,fingerprint)
   VALUES(NEW.id,NEW.revision,NEW.title,NEW.body,NEW.note_assets,NEW.updated,NEW.holds_foreign,
          (save->>'writer')::uuid,(save->>'operation')::uuid,save->>'fingerprint')
   ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
