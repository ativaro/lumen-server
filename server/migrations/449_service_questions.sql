-- A question a connected service asked in the middle of an app's call (rust/src/service_questions.rs), kept until the
-- very same call is made again with her answer, at most as long as a run waits. Only a new table.
CREATE TABLE service_questions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    service_id uuid NOT NULL REFERENCES service_access(id) ON DELETE CASCADE,
    -- The background work of an app that waits; empty for her click, which her page repeats itself.
    work text NOT NULL,
    -- The call she is asked about: connection revision, tool and arguments, hashed. The arguments are not kept.
    call text NOT NULL,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'answered', 'declined')),
    card jsonb NOT NULL,
    expires timestamptz NOT NULL,
    UNIQUE (user_id, service_id, work, call)
);
ALTER TABLE service_questions ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_service_questions ON service_questions USING (user_id = lumen_uid()) WITH CHECK (user_id = lumen_uid());
GRANT SELECT, INSERT, UPDATE, DELETE ON service_questions TO lumen_app;
