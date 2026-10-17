-- Code/test bodies follow the configured app-data destination, never an implicit local path.
CREATE TABLE code_app_assets (
 id uuid PRIMARY KEY,
 entry_id uuid NOT NULL REFERENCES code_library(id) ON DELETE CASCADE,
 owner_id uuid NOT NULL REFERENCES users(id),
 kind text NOT NULL CHECK(kind IN ('version','tests')),
 revision integer NOT NULL CHECK(revision>0),
 storage_target text NOT NULL REFERENCES storage_targets(id),
 object_key text NOT NULL,
 size integer NOT NULL CHECK(size BETWEEN 1 AND 1500000),
 sha256 text NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(entry_id,kind,revision)
);
ALTER TABLE code_app_assets ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_app_assets_private ON code_app_assets FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
 SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.owner_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON code_app_assets TO lumen_app;
