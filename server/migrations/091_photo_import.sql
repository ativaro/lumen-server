CREATE TABLE photo_imports (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 source_id uuid NOT NULL, source_path text NOT NULL, source_device bigint NOT NULL,
 source_inode bigint NOT NULL, storage_target text NOT NULL REFERENCES storage_targets(id),
 folder_id uuid REFERENCES file_folders(id), album_id uuid,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,workspace_id)
);
CREATE TABLE photo_import_items (
 import_id uuid NOT NULL, workspace_id uuid NOT NULL, position integer NOT NULL,
 path text NOT NULL, size bigint NOT NULL, stamp jsonb NOT NULL,
 mime text NOT NULL, state text NOT NULL CHECK(state IN ('pending','imported','duplicate','skipped','failed')),
 error text NOT NULL DEFAULT '', file_id uuid, sha256 text,
 PRIMARY KEY(import_id,position),
 FOREIGN KEY(import_id,workspace_id) REFERENCES photo_imports(id,workspace_id) ON DELETE CASCADE,
 FOREIGN KEY(file_id,workspace_id) REFERENCES files(id,workspace_id)
);
ALTER TABLE tasks ADD COLUMN photo_import_id uuid REFERENCES photo_imports(id);
CREATE INDEX tasks_photo_import ON tasks(photo_import_id,created DESC);
ALTER TABLE photo_imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_import_items ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_imports FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_imports FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY read_rows ON photo_import_items FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_import_items FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON photo_imports,photo_import_items TO lumen_app;
