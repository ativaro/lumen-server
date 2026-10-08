-- Originals remain immutable Drive files; previews are quota-accounted app data.
ALTER TABLE files DROP CONSTRAINT files_purpose_check;
ALTER TABLE files ADD CONSTRAINT files_purpose_check
 CHECK(purpose IN ('user','context','note_asset','task_result','photo_preview'));
CREATE UNIQUE INDEX files_photo_workspace ON files(id,workspace_id);
CREATE TABLE photos (
 file_id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 thumbnail_id uuid NOT NULL,
 preview_id uuid NOT NULL,
 width integer NOT NULL CHECK(width>0), height integer NOT NULL CHECK(height>0),
 metadata jsonb NOT NULL DEFAULT '{}', processor_version integer NOT NULL,
 processed_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(file_id,workspace_id) REFERENCES files(id,workspace_id),
 FOREIGN KEY(thumbnail_id,workspace_id) REFERENCES files(id,workspace_id),
 FOREIGN KEY(preview_id,workspace_id) REFERENCES files(id,workspace_id)
);
ALTER TABLE photos ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photos FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photos FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON photos TO lumen_app;
CREATE INDEX files_photo_feed ON files(workspace_id,created DESC,id DESC)
 WHERE current AND NOT trashed AND purpose='user' AND mime IN ('image/jpeg','image/png');
CREATE INDEX tasks_photo_source ON tasks(media_file,created DESC) WHERE kind='photo_process';
