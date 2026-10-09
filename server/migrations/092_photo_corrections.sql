ALTER TABLE photo_faces ADD COLUMN hidden boolean NOT NULL DEFAULT false;
CREATE TABLE photo_labels (
 family uuid PRIMARY KEY, workspace_id uuid NOT NULL,
 caption text NOT NULL DEFAULT '' CHECK(length(caption)<=5000),
 rating integer NOT NULL DEFAULT 0 CHECK(rating BETWEEN 0 AND 5),
 revision integer NOT NULL DEFAULT 1, updated timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(family,workspace_id) REFERENCES files(id,workspace_id) ON DELETE CASCADE
);
ALTER TABLE photo_labels ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_labels FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_labels FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON photo_labels TO lumen_app;
