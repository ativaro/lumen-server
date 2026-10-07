CREATE TABLE household (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 kind text NOT NULL CHECK(kind IN ('device','contract','event')),
 title text NOT NULL, provider text NOT NULL DEFAULT '', reference text NOT NULL DEFAULT '',
 starts date, due date, remind_days integer NOT NULL DEFAULT 30 CHECK(remind_days BETWEEN 0 AND 365),
 notes text NOT NULL DEFAULT '', file_ids uuid[] NOT NULL DEFAULT '{}',
 archived boolean NOT NULL DEFAULT false, revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX household_due ON household(workspace_id,due) WHERE NOT archived;
ALTER TABLE household ENABLE ROW LEVEL SECURITY;
CREATE POLICY household_read ON household FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY household_write ON household FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON household TO lumen_app;
