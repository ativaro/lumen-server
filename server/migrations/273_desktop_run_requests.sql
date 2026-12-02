ALTER TABLE desktop_actions
    ADD COLUMN run_call uuid UNIQUE REFERENCES assistant_tool_calls(id) ON DELETE CASCADE,
    ADD COLUMN run_backend integer,
    ADD COLUMN run_backend_start timestamptz,
    ADD COLUMN run_generation integer,
    ADD COLUMN run_request jsonb,
    ADD CONSTRAINT desktop_action_run_binding CHECK (
        (app IS NOT DISTINCT FROM 'computer' AND num_nonnulls(run_call,run_backend,run_backend_start,run_generation,run_request)=5)
        OR (app IS DISTINCT FROM 'computer' AND num_nonnulls(run_call,run_backend,run_backend_start,run_generation,run_request)=0));
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_payload;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IN ('companion','system','system_snapshot','wake','management','computer') AND app IS NOT NULL));
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_result;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_result CHECK (
 result IS NULL OR (state='completed' AND (
 (app IN ('system_snapshot','management') AND octet_length(result::text)<=8192)
 OR (app='computer' AND jsonb_typeof(result)='object'))));

CREATE VIEW live_computer_actions AS
SELECT a.id, a.user_id, a.device_id, a.run_call, a.state, t.id AS task_id, t.generation
FROM desktop_actions a
JOIN devices d ON d.id=a.device_id AND d.user_id=a.user_id
JOIN assistant_tool_calls c ON c.id=a.run_call
JOIN tasks t ON t.id=c.task_id
WHERE a.app='computer' AND a.expires>clock_timestamp()
  AND EXISTS (SELECT FROM pg_stat_activity p WHERE p.pid=a.run_backend AND p.backend_start=a.run_backend_start)
  AND NOT d.revoked AND 'desktop'=ANY(d.capabilities) AND d.inventory->'folder_listing'='true'::jsonb
  AND c.state='started' AND c.actor_id=a.user_id AND t.actor_id=a.user_id
  AND t.watched AND t.state='running' AND t.lease_until>clock_timestamp() AND t.generation=a.run_generation;
