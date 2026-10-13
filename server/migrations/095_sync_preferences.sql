CREATE TABLE sync_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 profile jsonb NOT NULL CHECK(jsonb_typeof(profile)='object'),
 enabled boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
ALTER TABLE sync_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_sync_preferences ON sync_preferences FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON sync_preferences TO lumen_app;
