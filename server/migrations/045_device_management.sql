CREATE TABLE device_management_grants (
 id uuid PRIMARY KEY, device_id uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
 delegate_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 operations text[] NOT NULL, revision integer NOT NULL DEFAULT 1,
 UNIQUE(device_id,delegate_id)
);
ALTER TABLE desktop_actions ADD COLUMN requested_by uuid REFERENCES users(id);
ALTER TABLE desktop_actions ADD COLUMN management jsonb;
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_payload;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system','system_snapshot','wake','management'))
);
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_result;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_result CHECK (
 result IS NULL OR (app IN ('system_snapshot','management') AND state='completed' AND octet_length(result::text)<=8192)
);
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_management CHECK (
 (app IS NOT DISTINCT FROM 'management' AND management IS NOT NULL AND requested_by IS NOT NULL) OR
 (app IS DISTINCT FROM 'management' AND management IS NULL AND requested_by IS NULL)
);
