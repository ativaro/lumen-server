-- Second factor log: one row per checked code. Events: `activate` (setting up), `sign_in` (one-time code at
-- sign-in), `recovery_code` (recovery code at sign-in) and `disable` (switched off with a recovery code through
-- /api/auth/recover). Never a code, a secret or a part of one: account, time, result and, for an accepted
-- one-time code, the step that matched relative to the server's step (-1, 0, +1).
-- The account reads its own rows, administrators all of them; only the server writes. Rows older than 90 days
-- are removed with each new row. Additive: a new table and a read helper.
CREATE TABLE second_factor_log (
 id bigserial PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 created timestamptz NOT NULL DEFAULT clock_timestamp(),
 event text NOT NULL CHECK(event IN ('activate','sign_in','recovery_code','disable')),
 accepted boolean NOT NULL,
 matched_window smallint CHECK(matched_window BETWEEN -1 AND 1),
 CHECK((matched_window IS NOT NULL)=(accepted AND event IN ('activate','sign_in')))
);
CREATE INDEX second_factor_log_user ON second_factor_log(user_id,created);
CREATE INDEX second_factor_log_created ON second_factor_log(created);
-- The app role has no grant on users; the policy asks this helper whether the current account administers.
CREATE FUNCTION lumen_admin() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM users WHERE id=lumen_uid() AND admin AND active)
$$;
REVOKE ALL ON FUNCTION lumen_admin() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_admin() TO lumen_app;
ALTER TABLE second_factor_log ENABLE ROW LEVEL SECURITY;
CREATE POLICY second_factor_log_read ON second_factor_log FOR SELECT USING(user_id=lumen_uid() OR lumen_admin());
GRANT SELECT ON second_factor_log TO lumen_app;
