ALTER TABLE tasks ADD COLUMN tools_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE tasks ADD COLUMN tool_device_id uuid REFERENCES devices(id);
CREATE TABLE assistant_tool_calls (
 id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 workspace_id uuid NOT NULL REFERENCES workspaces(id), actor_id uuid NOT NULL REFERENCES users(id),
 name text NOT NULL, arguments jsonb NOT NULL, result jsonb,
 sources jsonb NOT NULL DEFAULT '[]',
 state text NOT NULL DEFAULT 'started' CHECK(state IN ('started','completed','failed')),
 error text, created timestamptz NOT NULL DEFAULT now(), finished timestamptz
);
CREATE INDEX assistant_tool_task ON assistant_tool_calls(task_id,created);
ALTER TABLE assistant_tool_calls ENABLE ROW LEVEL SECURITY;
CREATE POLICY assistant_tool_read ON assistant_tool_calls FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY assistant_tool_write ON assistant_tool_calls FOR ALL USING(actor_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(actor_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON assistant_tool_calls TO lumen_app;
