CREATE TABLE photo_analysis (
 file_id uuid PRIMARY KEY, workspace_id uuid NOT NULL,
 model text NOT NULL, categories jsonb NOT NULL, analyzed_at timestamptz NOT NULL DEFAULT now(),
 revision integer NOT NULL DEFAULT 1,
 FOREIGN KEY(file_id,workspace_id) REFERENCES files(id,workspace_id) ON DELETE CASCADE
);
CREATE TABLE photo_people (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 name text NOT NULL DEFAULT '' CHECK(length(name)<=200), revision integer NOT NULL DEFAULT 1,
 UNIQUE(id,workspace_id)
);
CREATE TABLE photo_faces (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL, file_id uuid NOT NULL,
 person_id uuid NOT NULL, box real[] NOT NULL CHECK(array_length(box,1)=4),
 embedding real[] NOT NULL CHECK(array_length(embedding,1)=128),
 FOREIGN KEY(file_id,workspace_id) REFERENCES files(id,workspace_id) ON DELETE CASCADE,
 FOREIGN KEY(person_id,workspace_id) REFERENCES photo_people(id,workspace_id)
);
CREATE INDEX photo_faces_people ON photo_faces(workspace_id,person_id,file_id);
CREATE INDEX photo_faces_file ON photo_faces(file_id);
ALTER TABLE photo_analysis ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_people ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_faces ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_analysis FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_analysis FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY read_rows ON photo_people FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_people FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY read_rows ON photo_faces FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_faces FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON photo_analysis,photo_people,photo_faces TO lumen_app;
CREATE INDEX tasks_photo_analysis ON tasks(media_file,created DESC) WHERE kind='photo_analyze';
