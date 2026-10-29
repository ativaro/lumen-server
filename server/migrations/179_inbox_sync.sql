-- New derived cache only; existing mail references and bytes remain unchanged.
CREATE TABLE inbox_sync_state (
 account_id uuid PRIMARY KEY REFERENCES mail_accounts(id),
 user_id uuid NOT NULL REFERENCES users(id),
 folders jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(folders)='array'),
 cursor integer NOT NULL DEFAULT 0,
 discovered timestamptz,
 next_due timestamptz NOT NULL DEFAULT now(),
 requested boolean NOT NULL DEFAULT false,
 folders_truncated boolean NOT NULL DEFAULT false,
 last_error text NOT NULL DEFAULT '',
 revision bigint NOT NULL DEFAULT 1
);
ALTER TABLE inbox_sync_state ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_sync_private ON inbox_sync_state FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked
));
GRANT SELECT,INSERT,UPDATE ON inbox_sync_state TO lumen_app;
CREATE INDEX inbox_sync_due ON inbox_sync_state(next_due);
CREATE TABLE inbox_sync_folders (
 account_id uuid NOT NULL REFERENCES inbox_sync_state(account_id),
 user_id uuid NOT NULL REFERENCES users(id),
 folder text NOT NULL,
 validity bigint,
 uids jsonb CHECK(uids IS NULL OR jsonb_typeof(uids)='object'),
 checked_at timestamptz,
 before_uid bigint,
 lowest_missing bigint,
 complete boolean NOT NULL DEFAULT false,
 PRIMARY KEY(account_id,folder)
);
ALTER TABLE inbox_sync_folders ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_sync_folder_private ON inbox_sync_folders FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked
));
GRANT SELECT,INSERT,UPDATE,DELETE ON inbox_sync_folders TO lumen_app;
CREATE INDEX inbox_headers_recent ON inbox_message_states(account_id,folder,updated DESC);
