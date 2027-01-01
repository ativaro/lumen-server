-- "Deleted for good" for the bins whose rows must keep their id (references, offline queues that would send them
-- again): the row stays, emptied, and `purged` says when. A purged row lies in its bin for ever, its content never
-- comes back, also not through an older program. Foreign key actions and a change of owner stay possible, so only
-- trash state and content are held.
ALTER TABLE documents ADD COLUMN purged timestamptz,
 ADD CONSTRAINT documents_purged_stays CHECK(purged IS NULL OR deleted);
ALTER TABLE inbox_calendar_events ADD COLUMN purged timestamptz,
 ADD CONSTRAINT inbox_calendar_events_purged_stays CHECK(purged IS NULL OR coalesce(payload->>'_trashed'='true',false));
ALTER TABLE mail_drafts ADD COLUMN purged timestamptz,
 ADD CONSTRAINT mail_drafts_purged_stays CHECK(purged IS NULL OR state='declined');
ALTER TABLE code_library ADD COLUMN purged timestamptz,
 ADD CONSTRAINT code_library_purged_stays CHECK(purged IS NULL OR archived);
ALTER TABLE project_collections ADD COLUMN purged timestamptz,
 ADD CONSTRAINT project_collections_purged_stays CHECK(purged IS NULL OR archived);
ALTER TABLE project_items ADD COLUMN purged timestamptz,
 ADD CONSTRAINT project_items_purged_stays CHECK(purged IS NULL OR archived);
-- The calendar grants UPDATE by column (164); the other five grant it on the whole table.
GRANT UPDATE(purged) ON inbox_calendar_events TO lumen_app;

CREATE FUNCTION lumen_purged_stays() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,pg_temp AS $$
DECLARE held text;
BEGIN
 IF OLD.purged IS NOT NULL THEN
  FOREACH held IN ARRAY TG_ARGV LOOP
   IF to_jsonb(NEW)->held IS DISTINCT FROM to_jsonb(OLD)->held THEN
    RAISE EXCEPTION 'deleted for good' USING ERRCODE='23514';
   END IF;
  END LOOP;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_purged_stays() FROM PUBLIC;
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,title,body,note_assets,memory_meta ON documents
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','title','body','note_assets','memory_meta');
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,payload,starts_at,ends_at ON inbox_calendar_events
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','payload','starts_at','ends_at');
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,recipients,subject,body,details ON mail_drafts
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','recipients','subject','body','details');
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,title,description,definition ON code_library
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','title','description','definition');
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,title,notes ON project_collections
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','title','notes');
CREATE TRIGGER purged_stays BEFORE UPDATE OF purged,title,notes,goal,attachments ON project_items
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_stays('purged','title','notes','goal','attachments');

-- Every Drive inventory asks for the newest deletion for good among the owners the account reaches.
CREATE INDEX events_drive_purged ON events (subject, id) WHERE kind='drive.purged';
