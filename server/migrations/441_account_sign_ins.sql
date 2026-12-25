-- A connected account whose sign-in the provider ended, or whose provider does not answer for now, and since when
-- (rust/src/account_sign_in.rs). One row for each account and what it is used for. Only a new table.
CREATE TABLE account_sign_ins (
    account_id uuid NOT NULL,
    store text NOT NULL CHECK (store IN ('mail', 'calendar', 'contacts')),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    failing_since timestamptz,
    ended timestamptz,
    PRIMARY KEY (account_id, store)
);
ALTER TABLE account_sign_ins ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_account_sign_ins ON account_sign_ins USING (user_id = lumen_uid()) WITH CHECK (user_id = lumen_uid());
GRANT SELECT, INSERT, UPDATE, DELETE ON account_sign_ins TO lumen_app;

CREATE FUNCTION lumen_sign_in_ended(account uuid, used text) RETURNS boolean
LANGUAGE sql STABLE AS $$
 SELECT EXISTS(SELECT 1 FROM account_sign_ins WHERE account_id = account AND store = used AND ended IS NOT NULL)
$$;
GRANT EXECUTE ON FUNCTION lumen_sign_in_ended(uuid, text) TO lumen_app;
