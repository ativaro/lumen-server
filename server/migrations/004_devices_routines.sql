CREATE TABLE devices (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), name text NOT NULL,
 token_hash text UNIQUE NOT NULL, revoked boolean NOT NULL DEFAULT false,
 last_seen timestamptz, last_backup timestamptz, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE routines (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id), user_id uuid NOT NULL REFERENCES users(id),
 name text NOT NULL, kind text NOT NULL, prompt text NOT NULL, trigger text NOT NULL,
 interval_minutes integer NOT NULL CHECK(interval_minutes>=15), cron text NOT NULL, timezone text NOT NULL,
 enabled boolean NOT NULL DEFAULT false, next_run timestamptz NOT NULL DEFAULT now(),
 last_event bigint NOT NULL DEFAULT 0, last_fingerprint text NOT NULL DEFAULT '', created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE routines ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_routines ON routines FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id) IS NOT NULL)
 WITH CHECK(user_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON routines TO lumen_app;
ALTER TABLE tasks ADD COLUMN routine_id uuid REFERENCES routines(id) ON DELETE SET NULL;
CREATE TABLE notifications (
 id bigserial PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 task_id uuid REFERENCES tasks(id), title text NOT NULL, read boolean NOT NULL DEFAULT false, created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_notifications ON notifications FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id) IS NOT NULL);
GRANT SELECT,UPDATE ON notifications TO lumen_app;
