-- Only the authenticated server writes here. An account's last change ID is
-- its version. Accounts without a change start at zero, without a backfill.
CREATE TABLE people_history (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 created timestamptz NOT NULL DEFAULT clock_timestamp(),
 actor_id uuid NOT NULL REFERENCES users(id),
 target_id uuid REFERENCES users(id),
 kind text NOT NULL CHECK (kind IN ('role','disable','invite')),
 old_admin boolean,
 new_admin boolean,
 CHECK (actor_id <> target_id),
 CHECK ((kind='invite') = (target_id IS NULL)),
 CHECK ((kind='role') = (old_admin IS NOT NULL) AND (kind='role') = (new_admin IS NOT NULL)),
 CHECK (old_admin <> new_admin)
);
CREATE INDEX people_history_target ON people_history(target_id,id DESC);
REVOKE ALL ON people_history FROM PUBLIC, lumen_app;
