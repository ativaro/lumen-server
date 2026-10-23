CREATE TABLE installation_setup (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 step integer NOT NULL DEFAULT 0 CHECK(step BETWEEN 0 AND 2),
 completed boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
ALTER TABLE installation_setup ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_installation_setup ON installation_setup FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,UPDATE ON installation_setup TO lumen_app;
