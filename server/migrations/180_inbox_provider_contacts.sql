-- Optional, newly authorized provider cache; personal contacts are never rewritten.
CREATE TABLE inbox_contact_sources (
 account_id uuid PRIMARY KEY REFERENCES mail_accounts(id),
 user_id uuid NOT NULL REFERENCES users(id),
 config_cipher text NOT NULL,
 revision bigint NOT NULL DEFAULT 1,
 scan_id uuid,
 complete_id uuid,
 page_token text,
 pages integer NOT NULL DEFAULT 0,
 scanned integer NOT NULL DEFAULT 0,
 synced timestamptz
);
ALTER TABLE inbox_contact_sources ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_contact_source_private ON inbox_contact_sources FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked
));
GRANT SELECT,INSERT,UPDATE,DELETE ON inbox_contact_sources TO lumen_app;
CREATE TABLE inbox_provider_contacts (
 id uuid NOT NULL,
 account_id uuid NOT NULL REFERENCES inbox_contact_sources(account_id),
 user_id uuid NOT NULL REFERENCES users(id),
 scan_id uuid NOT NULL,
 payload jsonb NOT NULL,
 PRIMARY KEY(id,scan_id)
);
ALTER TABLE inbox_provider_contacts ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_provider_contact_private ON inbox_provider_contacts FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked
));
GRANT SELECT,INSERT,UPDATE,DELETE ON inbox_provider_contacts TO lumen_app;
CREATE INDEX inbox_provider_contact_account ON inbox_provider_contacts(account_id,scan_id,id);
