ALTER TABLE desktop_actions ALTER COLUMN file_id DROP NOT NULL;
ALTER TABLE desktop_actions ADD COLUMN app text;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system'))
);
