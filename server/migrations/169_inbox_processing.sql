ALTER TABLE inbox_rules ADD COLUMN last_error text NOT NULL DEFAULT '';
ALTER TABLE inbox_rules ADD COLUMN checked_at timestamptz;
GRANT UPDATE(last_error,checked_at) ON inbox_rules TO lumen_app;
CREATE TABLE inbox_account_processing (
 account_id uuid PRIMARY KEY REFERENCES mail_accounts(id),
 owner_id uuid NOT NULL REFERENCES users(id),
 polled_at timestamptz,
 validity bigint,
 latest_uid bigint,
 last_error text NOT NULL DEFAULT '',
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_account_processing ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_processing_private ON inbox_account_processing FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON inbox_account_processing TO lumen_app;
