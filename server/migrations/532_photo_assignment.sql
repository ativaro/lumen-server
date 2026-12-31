-- Consent to finish early belongs only to the request that gave it.
ALTER TABLE photo_imports ADD COLUMN partial_task uuid;
-- Where an assignment that gave its photo place back goes on: the last picture done and the album files used so far.
ALTER TABLE photo_imports ADD COLUMN resume jsonb;

-- No names, locations, captions or identifiers of the deleted photos.
CREATE TABLE photo_import_exclusions (
 owner_user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
 sha256 text NOT NULL, size bigint NOT NULL,
 PRIMARY KEY(owner_user_id,sha256,size)
);
ALTER TABLE photo_import_exclusions ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_exclusions ON photo_import_exclusions USING (owner_user_id=lumen_uid());
GRANT SELECT,DELETE ON photo_import_exclusions TO lumen_app;
