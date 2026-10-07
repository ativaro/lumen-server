CREATE TABLE documents (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 author_id uuid NOT NULL REFERENCES users(id), kind text NOT NULL CHECK(kind IN ('note','memory','project')),
 title text NOT NULL, body text NOT NULL DEFAULT '', revision int NOT NULL DEFAULT 1,
 confirmed boolean NOT NULL DEFAULT false, deleted boolean NOT NULL DEFAULT false,
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE events (
 id bigserial PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 kind text NOT NULL, payload jsonb NOT NULL, created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
CREATE POLICY documents_read ON documents FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY documents_insert ON documents FOR INSERT WITH CHECK(lumen_role(workspace_id) IN ('manager','editor') AND author_id=lumen_uid());
CREATE POLICY documents_update ON documents FOR UPDATE USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
ALTER TABLE events ENABLE ROW LEVEL SECURITY;
CREATE POLICY events_read ON events FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY events_insert ON events FOR INSERT WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON documents TO lumen_app;
GRANT SELECT,INSERT ON events TO lumen_app;
GRANT USAGE,SELECT ON SEQUENCE events_id_seq TO lumen_app;
CREATE INDEX documents_workspace ON documents(workspace_id,updated DESC);
CREATE INDEX events_workspace ON events(workspace_id,id);
