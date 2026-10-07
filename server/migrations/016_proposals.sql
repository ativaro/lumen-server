CREATE TABLE proposals (
 id uuid PRIMARY KEY, task_id uuid NOT NULL REFERENCES tasks(id),
 workspace_id uuid NOT NULL REFERENCES workspaces(id), author_id uuid NOT NULL REFERENCES users(id),
 document_id uuid REFERENCES documents(id), document_revision integer NOT NULL,
 title text NOT NULL, body text NOT NULL, before jsonb NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','applied','revoked')),
 expires timestamptz NOT NULL DEFAULT now()+interval '24 hours',
 created timestamptz NOT NULL DEFAULT now(), applied_by uuid REFERENCES users(id)
);
ALTER TABLE proposals ENABLE ROW LEVEL SECURITY;
CREATE POLICY proposals_read ON proposals FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY proposals_write ON proposals FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON proposals TO lumen_app;
ALTER TABLE documents ADD COLUMN source_task uuid REFERENCES tasks(id);
