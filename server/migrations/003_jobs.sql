CREATE TABLE files (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 author_id uuid NOT NULL REFERENCES users(id), name text NOT NULL, mime text NOT NULL,
 size bigint NOT NULL, sha256 text NOT NULL, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE tasks (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id), actor_id uuid NOT NULL REFERENCES users(id),
 title text NOT NULL, prompt text NOT NULL, kind text NOT NULL DEFAULT 'assistant',
 state text NOT NULL DEFAULT 'queued', target text NOT NULL DEFAULT 'server',
 result text NOT NULL DEFAULT '', error text NOT NULL DEFAULT '',
 context_ids jsonb NOT NULL DEFAULT '[]', revision int NOT NULL DEFAULT 1,
 idempotency_key text NOT NULL, request_hash text NOT NULL, engine_session text,
 dismissed boolean NOT NULL DEFAULT false, created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(actor_id,idempotency_key)
);
CREATE TABLE providers (
 user_id uuid PRIMARY KEY REFERENCES users(id), config_cipher text NOT NULL,
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE outbox (task_id uuid PRIMARY KEY REFERENCES tasks(id), queued boolean NOT NULL DEFAULT false);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['files','tasks'] LOOP
 EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
 EXECUTE format('CREATE POLICY read_rows ON %I FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL)',t);
 EXECUTE format('CREATE POLICY write_rows ON %I FOR ALL USING(lumen_role(workspace_id) IN (''manager'',''editor'')) WITH CHECK(lumen_role(workspace_id) IN (''manager'',''editor''))',t);
 EXECUTE format('GRANT SELECT,INSERT,UPDATE,DELETE ON %I TO lumen_app',t);
 END LOOP;
END $$;
GRANT INSERT ON outbox TO lumen_app;
CREATE INDEX tasks_workspace ON tasks(workspace_id,created DESC);
