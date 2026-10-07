ALTER TABLE tasks ADD COLUMN generation integer NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN handoff_hops integer NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN checkpoint text NOT NULL DEFAULT '';
CREATE TABLE handoffs (
 id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 generation integer NOT NULL, source text NOT NULL, target text NOT NULL,
 checkpoint text NOT NULL, artifact_id uuid REFERENCES files(id),
 idempotency_key text NOT NULL, request_hash text NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(task_id,idempotency_key), UNIQUE(task_id,generation)
);
ALTER TABLE handoffs ENABLE ROW LEVEL SECURITY;
CREATE POLICY handoff_read ON handoffs FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY handoff_write ON handoffs FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON handoffs TO lumen_app;
