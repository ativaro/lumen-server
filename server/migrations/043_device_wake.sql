ALTER TABLE devices ADD COLUMN wake_profile jsonb;
ALTER TABLE desktop_actions ADD COLUMN wake_target uuid REFERENCES devices(id);
ALTER TABLE desktop_actions ADD COLUMN wake_profile jsonb;
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_payload;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system','system_snapshot','wake'))
);
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_wake CHECK (
 (app IS NOT DISTINCT FROM 'wake' AND wake_target IS NOT NULL AND wake_profile IS NOT NULL) OR
 (app IS DISTINCT FROM 'wake' AND wake_target IS NULL AND wake_profile IS NULL)
);
