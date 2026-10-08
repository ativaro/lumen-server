CREATE TABLE memory_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 enabled boolean NOT NULL DEFAULT false,
 learn boolean NOT NULL DEFAULT false,
 solutions boolean NOT NULL DEFAULT true,
 automatic boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
ALTER TABLE memory_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_memory_preferences ON memory_preferences FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON memory_preferences TO lumen_app;
ALTER TABLE tasks ADD COLUMN memory_learning text NOT NULL DEFAULT ''
 CHECK(memory_learning IN ('','running','completed','skipped','failed'));
ALTER TABLE proposals ADD COLUMN memory_meta jsonb NOT NULL DEFAULT '{}'
 CHECK(jsonb_typeof(memory_meta)='object');
CREATE TABLE memory_forgotten (
 workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 digest text NOT NULL,
 PRIMARY KEY(workspace_id,digest)
);
ALTER TABLE memory_forgotten ENABLE ROW LEVEL SECURITY;
CREATE POLICY memory_forgotten_access ON memory_forgotten FOR ALL
 USING(lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT ON memory_forgotten TO lumen_app;
