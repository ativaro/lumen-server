-- A Photos library is addressed as a resource, independently of legacy ACL storage.
-- Additive only: existing folders, revisions, memberships and RLS are unchanged.
ALTER TABLE photo_libraries ADD COLUMN id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE photo_libraries ADD CONSTRAINT photo_libraries_id_key UNIQUE(id);
