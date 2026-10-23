ALTER TABLE tasks ADD COLUMN photo_background boolean NOT NULL DEFAULT false;
ALTER TABLE tasks ADD CONSTRAINT background_photo_task CHECK
 (NOT photo_background OR (kind='photo_process' AND target='server' AND NOT tools_enabled));
CREATE INDEX tasks_background_photo_active ON tasks(actor_id)
 WHERE photo_background AND state NOT IN ('completed','failed','cancelled','interrupted');
