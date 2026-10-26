ALTER TABLE mail_accounts ADD COLUMN auth_provider text NOT NULL DEFAULT '' CHECK(auth_provider IN ('','google','microsoft'));
ALTER TABLE mail_accounts ADD COLUMN oauth_subject text NOT NULL DEFAULT '';
CREATE UNIQUE INDEX mail_oauth_identity ON mail_accounts(user_id,auth_provider,oauth_subject)
 WHERE auth_provider<>'' AND NOT revoked;

CREATE TABLE inbox_oauth_tokens (
 account_id uuid PRIMARY KEY REFERENCES mail_accounts(id),
 user_id uuid NOT NULL REFERENCES users(id),
 config_cipher text NOT NULL
);
ALTER TABLE inbox_oauth_tokens ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_oauth_token_private ON inbox_oauth_tokens FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON inbox_oauth_tokens TO lumen_app;

CREATE TABLE inbox_oauth_flows (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id),
 requester_session text NOT NULL,
 provider text NOT NULL CHECK(provider IN ('google','microsoft')),
 state_hash text UNIQUE NOT NULL,
 account_id uuid REFERENCES mail_accounts(id),
 account_revision integer,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','launched','ready','failed','cancelled','complete')),
 config_cipher text NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 expires timestamptz NOT NULL DEFAULT now()+interval '10 minutes'
);
CREATE INDEX inbox_oauth_flow_owner ON inbox_oauth_flows(user_id,created);
ALTER TABLE inbox_oauth_flows ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_oauth_flow_private ON inbox_oauth_flows FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON inbox_oauth_flows TO lumen_app;
