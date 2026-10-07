CREATE TABLE file_folders (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 200),
 created timestamptz NOT NULL DEFAULT now(), UNIQUE(workspace_id,name)
);
ALTER TABLE file_folders ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON file_folders FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON file_folders FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON file_folders TO lumen_app;
ALTER TABLE files ADD COLUMN folder_id uuid REFERENCES file_folders(id);
ALTER TABLE files ADD COLUMN trashed boolean NOT NULL DEFAULT false;
ALTER TABLE files ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE files ADD COLUMN updated timestamptz NOT NULL DEFAULT now();
UPDATE files SET updated=created;
DROP INDEX files_current_name;
CREATE UNIQUE INDEX files_current_name ON files(workspace_id,coalesce(folder_id,'00000000-0000-0000-0000-000000000000'::uuid),name) WHERE current AND NOT trashed;
CREATE TABLE file_favorites (
 user_id uuid NOT NULL REFERENCES users(id), family uuid NOT NULL,
 workspace_id uuid NOT NULL REFERENCES workspaces(id), PRIMARY KEY(user_id,family)
);
ALTER TABLE file_favorites ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_rows ON file_favorites FOR ALL USING(user_id=current_setting('lumen.user_id')::uuid AND lumen_role(workspace_id) IS NOT NULL) WITH CHECK(user_id=current_setting('lumen.user_id')::uuid AND lumen_role(workspace_id) IS NOT NULL);
GRANT SELECT,INSERT,DELETE ON file_favorites TO lumen_app;
