-- The person's own access to a private Git host for cloning into a Code project, encrypted with the service key like
-- every saved access. Additive: one new table, no existing row changes.
CREATE TABLE code_git_access (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    origin text NOT NULL,
    config_cipher text NOT NULL,
    created timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, origin)
);
ALTER TABLE code_git_access ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_git_access_own ON code_git_access USING (user_id = lumen_uid()) WITH CHECK (user_id = lumen_uid());
GRANT SELECT, INSERT, UPDATE, DELETE ON code_git_access TO lumen_app;
