ALTER TABLE tasks ADD COLUMN photo_recipe jsonb;
CREATE TABLE photo_variants (
 file_id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 source_id uuid NOT NULL, task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
 recipe jsonb NOT NULL, renderer int NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(file_id,workspace_id) REFERENCES files(id,workspace_id) ON DELETE CASCADE
);
ALTER TABLE photo_variants ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_variants FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_variants FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON photo_variants TO lumen_app;
CREATE INDEX photo_variants_source ON photo_variants(source_id,created);
