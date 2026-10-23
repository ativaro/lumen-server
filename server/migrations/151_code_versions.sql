-- Historical versions begin with the currently stored revision; older text is not invented.
CREATE TABLE code_library_versions (
 entry_id uuid NOT NULL,
 owner_id uuid NOT NULL,
 revision integer NOT NULL CHECK(revision>0),
 value jsonb NOT NULL,
 saved_at timestamptz NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(entry_id,revision),
 FOREIGN KEY(entry_id,owner_id) REFERENCES code_library(id,owner_id) ON DELETE CASCADE
);
ALTER TABLE code_library_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_version_owner ON code_library_versions FOR SELECT
 USING(owner_id=lumen_uid() AND lumen_code_account_active());
GRANT SELECT ON code_library_versions TO lumen_app;

CREATE FUNCTION lumen_remember_code_version() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF TG_OP='UPDATE' AND NEW.revision=OLD.revision THEN RETURN NEW; END IF;
 INSERT INTO code_library_versions(entry_id,owner_id,revision,value,saved_at)
 VALUES(NEW.id,NEW.owner_id,NEW.revision,
  jsonb_build_object('kind',NEW.kind,'title',NEW.title,'description',NEW.description,
   'definition',NEW.definition,'project_id',NEW.project_id),NEW.updated)
 ON CONFLICT(entry_id,revision) DO NOTHING;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_remember_code_version() FROM PUBLIC;
CREATE TRIGGER remember_code_version AFTER INSERT OR UPDATE ON code_library
 FOR EACH ROW EXECUTE FUNCTION lumen_remember_code_version();
INSERT INTO code_library_versions(entry_id,owner_id,revision,value,saved_at)
 SELECT id,owner_id,revision,jsonb_build_object('kind',kind,'title',title,
  'description',description,'definition',definition,'project_id',project_id),updated
 FROM code_library;
