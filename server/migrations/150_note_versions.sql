-- Notes keep immutable content versions; current document ACLs govern every read.
CREATE TABLE note_versions (
 document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 revision integer NOT NULL CHECK(revision>0),
 title text NOT NULL,
 body text NOT NULL,
 note_assets jsonb NOT NULL DEFAULT '[]',
 updated timestamptz NOT NULL,
 PRIMARY KEY(document_id,revision)
);
ALTER TABLE note_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY note_versions_read ON note_versions FOR SELECT USING(
 EXISTS(SELECT 1 FROM documents d WHERE d.id=document_id AND d.kind='note'));
GRANT SELECT ON note_versions TO lumen_app;

INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated)
 SELECT id,revision,title,body,note_assets,updated FROM documents WHERE kind='note' AND NOT deleted;

CREATE FUNCTION lumen_note_version() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF NEW.kind!='note' THEN RETURN NEW; END IF;
 IF TG_OP='UPDATE' AND OLD.kind='note' AND NOT OLD.deleted AND
    (NEW.deleted OR (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  INSERT INTO note_versions VALUES(OLD.id,OLD.revision,OLD.title,OLD.body,OLD.note_assets,OLD.updated)
   ON CONFLICT DO NOTHING;
 END IF;
 IF NOT NEW.deleted AND (TG_OP='INSERT' OR OLD.deleted OR
    (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  INSERT INTO note_versions VALUES(NEW.id,NEW.revision,NEW.title,NEW.body,NEW.note_assets,NEW.updated)
   ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_note_version() FROM PUBLIC;
CREATE TRIGGER note_version AFTER INSERT OR UPDATE ON documents
 FOR EACH ROW EXECUTE FUNCTION lumen_note_version();
CREATE INDEX documents_note_trash ON documents(updated DESC,id) WHERE kind='note' AND deleted;
