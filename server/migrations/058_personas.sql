CREATE TABLE persona_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 profile jsonb NOT NULL CHECK(jsonb_typeof(profile)='object'),
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
ALTER TABLE persona_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_persona ON persona_preferences FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON persona_preferences TO lumen_app;
ALTER TABLE tasks ADD COLUMN persona_choice text NOT NULL DEFAULT ''
 CHECK(persona_choice IN ('','guide','professional','companion','challenger','maker'));
