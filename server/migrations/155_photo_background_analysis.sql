ALTER TABLE photo_libraries ADD COLUMN auto_analysis boolean NOT NULL DEFAULT true;
ALTER TABLE tasks DROP CONSTRAINT background_photo_task;
ALTER TABLE tasks ADD CONSTRAINT background_photo_task CHECK
 (NOT photo_background OR (kind IN ('photo_process','photo_analyze') AND target='server' AND NOT tools_enabled));
CREATE INDEX tasks_photo_analysis_source ON tasks(media_file,created DESC,id DESC) WHERE kind='photo_analyze';
