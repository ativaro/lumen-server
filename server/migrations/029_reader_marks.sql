CREATE TABLE reader_marks (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 file_id uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 author_id uuid NOT NULL REFERENCES users(id), page integer NOT NULL CHECK(page BETWEEN 1 AND 2000),
 quote text NOT NULL, note text NOT NULL, created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reader_marks_file ON reader_marks(file_id,page,created);
ALTER TABLE reader_marks ENABLE ROW LEVEL SECURITY;
CREATE POLICY mark_read ON reader_marks FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY mark_write ON reader_marks FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,DELETE ON reader_marks TO lumen_app;
