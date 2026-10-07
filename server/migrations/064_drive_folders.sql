ALTER TABLE file_folders ADD COLUMN parent_id uuid;
ALTER TABLE file_folders ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE file_folders ADD COLUMN trashed boolean NOT NULL DEFAULT false;
ALTER TABLE file_folders ADD CONSTRAINT folder_workspace_identity UNIQUE(id,workspace_id);
ALTER TABLE file_folders ADD CONSTRAINT folder_parent_workspace
 FOREIGN KEY(parent_id,workspace_id) REFERENCES file_folders(id,workspace_id);
ALTER TABLE file_folders ADD CONSTRAINT folder_not_own_parent CHECK(parent_id IS DISTINCT FROM id);
ALTER TABLE file_folders DROP CONSTRAINT file_folders_workspace_id_name_key;
CREATE UNIQUE INDEX folder_sibling_name ON file_folders(workspace_id,parent_id,name)
 NULLS NOT DISTINCT WHERE NOT trashed;

ALTER TABLE files ADD COLUMN upload_fingerprint text;
