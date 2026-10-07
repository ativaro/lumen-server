ALTER TABLE documents ADD COLUMN ai_allowed boolean NOT NULL DEFAULT false;
ALTER TABLE documents ADD COLUMN collection text GENERATED ALWAYS AS
 (CASE WHEN strpos(note_path, '/') > 0 THEN regexp_replace(note_path, '/[^/]*$', '') ELSE '' END) STORED;
CREATE INDEX documents_collection ON documents(workspace_id,collection) WHERE kind='note' AND NOT deleted;

-- Keep empty collections; populated desktop folders are also listed from documents.
CREATE TABLE note_collections (
 workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 512),
 PRIMARY KEY(workspace_id,name)
);
ALTER TABLE note_collections ENABLE ROW LEVEL SECURITY;
CREATE POLICY collections_read ON note_collections FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY collections_insert ON note_collections FOR INSERT WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY collections_delete ON note_collections FOR DELETE USING(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,DELETE ON note_collections TO lumen_app;
