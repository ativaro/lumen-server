CREATE TABLE sources (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 root_key text NOT NULL, title text NOT NULL, created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(workspace_id,root_key)
);
ALTER TABLE sources ENABLE ROW LEVEL SECURITY;
CREATE POLICY source_read ON sources FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY source_write ON sources FOR ALL USING(lumen_role(workspace_id)='manager') WITH CHECK(lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE,DELETE ON sources TO lumen_app;
