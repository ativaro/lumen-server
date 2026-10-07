ALTER TABLE files ADD COLUMN purpose text NOT NULL DEFAULT 'user'
 CHECK(purpose IN ('user','context','note_asset','task_result'));
ALTER TABLE files ADD COLUMN saved_from uuid REFERENCES files(id);
-- Foreign-key provenance, never filename guessing. Preserve already-organized user files.
UPDATE files f SET purpose='task_result'
 WHERE EXISTS(SELECT 1 FROM tasks t WHERE t.artifact_id=f.id AND t.workspace_id=f.workspace_id)
 AND f.current AND NOT EXISTS(SELECT 1 FROM files sibling WHERE sibling.family=f.family AND sibling.id!=f.id)
 AND f.version=1 AND f.revision=1 AND f.folder_id IS NULL AND NOT f.trashed
 AND NOT EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family);
DROP INDEX files_current_name;
CREATE UNIQUE INDEX files_current_name ON files(workspace_id,coalesce(folder_id,'00000000-0000-0000-0000-000000000000'::uuid),name)
 WHERE current AND NOT trashed AND purpose='user';
CREATE INDEX files_workspace_purpose ON files(workspace_id,purpose);
ALTER TABLE storage_classes DROP CONSTRAINT storage_classes_name_check;
ALTER TABLE storage_classes ADD CHECK(name IN ('data','app_data','backup'));
INSERT INTO storage_classes(name,target_id) SELECT 'app_data',target_id FROM storage_classes WHERE name='data';
