CREATE TABLE mail_targets (
 id uuid PRIMARY KEY, host text NOT NULL, port integer NOT NULL CHECK(port BETWEEN 1 AND 65535),
 protocol text NOT NULL CHECK(protocol IN ('imap','smtp')), tls text NOT NULL CHECK(tls IN ('ssl','starttls')),
 revoked boolean NOT NULL DEFAULT false, UNIQUE(host,port,protocol,tls)
);
CREATE TABLE mail_accounts (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 title text NOT NULL, address text NOT NULL, config_cipher text NOT NULL,
 imap_target uuid NOT NULL REFERENCES mail_targets(id), smtp_target uuid NOT NULL REFERENCES mail_targets(id),
 revoked boolean NOT NULL DEFAULT false, created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE mail_accounts ENABLE ROW LEVEL SECURITY;
CREATE POLICY mail_owner ON mail_accounts FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON mail_accounts TO lumen_app;
CREATE TABLE mail_drafts (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), workspace_id uuid NOT NULL REFERENCES workspaces(id),
 account_id uuid NOT NULL REFERENCES mail_accounts(id), recipients jsonb NOT NULL, subject text NOT NULL, body text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','accepted','uncertain','declined')),
 created timestamptz NOT NULL DEFAULT now(), started timestamptz, expires timestamptz NOT NULL DEFAULT now()+interval '24 hours'
);
ALTER TABLE mail_drafts ENABLE ROW LEVEL SECURITY;
CREATE POLICY mail_draft_owner ON mail_drafts FOR ALL USING(user_id=lumen_uid() AND lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON mail_drafts TO lumen_app;
