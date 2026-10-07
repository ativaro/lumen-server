DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='lumen_app') THEN CREATE ROLE lumen_app NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$;
CREATE TABLE users (
 id uuid PRIMARY KEY, email text NOT NULL UNIQUE, name text NOT NULL,
 password_hash text NOT NULL, admin boolean NOT NULL DEFAULT false,
 active boolean NOT NULL DEFAULT true, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE workspaces (
 id uuid PRIMARY KEY, title text NOT NULL, private boolean NOT NULL DEFAULT true,
 owner_id uuid NOT NULL REFERENCES users(id), created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE memberships (
 workspace_id uuid NOT NULL REFERENCES workspaces(id), user_id uuid NOT NULL REFERENCES users(id),
 role text NOT NULL CHECK (role IN ('manager','editor','reader')), PRIMARY KEY(workspace_id,user_id)
);
CREATE TABLE sessions (
 token_hash text PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
 csrf text NOT NULL, expires timestamptz NOT NULL, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE invitations (
 token_hash text PRIMARY KEY, created_by uuid NOT NULL REFERENCES users(id),
 expires timestamptz NOT NULL, used boolean NOT NULL DEFAULT false
);
CREATE TABLE login_limits (key text PRIMARY KEY, attempts int NOT NULL, until timestamptz NOT NULL);
CREATE FUNCTION lumen_uid() RETURNS uuid LANGUAGE sql STABLE AS $$
 SELECT nullif(current_setting('lumen.user_id',true),'')::uuid
$$;
CREATE FUNCTION lumen_role(w uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT m.role FROM memberships m JOIN users u ON u.id=m.user_id
 WHERE m.workspace_id=w AND m.user_id=lumen_uid() AND u.active
$$;
REVOKE ALL ON FUNCTION lumen_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_role(uuid) TO lumen_app;
ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
CREATE POLICY workspace_read ON workspaces FOR SELECT USING (lumen_role(id) IS NOT NULL);
CREATE POLICY membership_read ON memberships FOR SELECT USING (lumen_role(workspace_id) IS NOT NULL);
GRANT USAGE ON SCHEMA public TO lumen_app;
GRANT SELECT ON workspaces,memberships TO lumen_app;
