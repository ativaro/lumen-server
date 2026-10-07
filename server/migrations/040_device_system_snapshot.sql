ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_payload;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system','system_snapshot'))
);
ALTER TABLE desktop_actions ADD COLUMN result jsonb;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_result CHECK (
 result IS NULL OR (app='system_snapshot' AND state='completed' AND octet_length(result::text)<=8192)
);
