CREATE TABLE automatic_model_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 daily_limit integer NOT NULL CHECK(daily_limit BETWEEN 1 AND 4096),
 revision integer NOT NULL DEFAULT 1 CHECK(revision >= 1)
);
ALTER TABLE automatic_model_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_automatic_model_preferences ON automatic_model_preferences
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON automatic_model_preferences TO lumen_app;
CREATE INDEX tasks_automatic_model_window ON tasks(actor_id,created DESC)
 WHERE NOT manual_run AND (routine_id IS NOT NULL AND kind='assistant' OR idempotency_key LIKE 'block:%');
