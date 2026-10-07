ALTER TABLE mail_targets DROP CONSTRAINT mail_targets_protocol_check;
ALTER TABLE mail_targets ADD CHECK(protocol IN ('imap','smtp','caldav'));
ALTER TABLE mail_targets ADD CHECK(protocol <> 'caldav' OR tls='ssl');
CREATE TABLE calendar_accounts (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 title text NOT NULL, target_id uuid NOT NULL REFERENCES mail_targets(id), path text NOT NULL, config_cipher text NOT NULL,
 revoked boolean NOT NULL DEFAULT false, created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE calendar_accounts ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_owner ON calendar_accounts FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON calendar_accounts TO lumen_app;
CREATE TABLE calendar_proposals (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 account_id uuid NOT NULL REFERENCES calendar_accounts(id), request_hash text NOT NULL, payload jsonb NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','accepted','conflict','uncertain','declined')),
 created timestamptz NOT NULL DEFAULT now(), started timestamptz, expires timestamptz NOT NULL DEFAULT now()+interval '24 hours'
);
ALTER TABLE calendar_proposals ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_proposal_owner ON calendar_proposals FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON calendar_proposals TO lumen_app;
