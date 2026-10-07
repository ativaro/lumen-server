CREATE TABLE service_access (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 title text NOT NULL, origin text NOT NULL, config_cipher text NOT NULL,
 revision integer NOT NULL DEFAULT 1, revoked boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE service_access ENABLE ROW LEVEL SECURITY;
CREATE POLICY service_owner ON service_access FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id) IS NOT NULL) WITH CHECK(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON service_access TO lumen_app;
CREATE TABLE service_calls (
 id uuid PRIMARY KEY, service_id uuid NOT NULL REFERENCES service_access(id),
 user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 service_revision integer NOT NULL, operation text NOT NULL, body jsonb NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','executing','completed','failed','uncertain','declined')),
 status_code integer, result jsonb,
 created timestamptz NOT NULL DEFAULT now(), expires timestamptz NOT NULL DEFAULT now()+interval '15 minutes'
);
ALTER TABLE service_calls ENABLE ROW LEVEL SECURITY;
CREATE POLICY service_call_owner ON service_calls FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id) IS NOT NULL) WITH CHECK(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON service_calls TO lumen_app;
