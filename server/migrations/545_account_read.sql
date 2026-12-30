-- The last read belongs to the account, or to the selected contact service.
-- Old accounts have no evidence yet. Sign-in backoff and sync cursors stay independent.
ALTER TABLE mail_accounts ADD COLUMN read_check jsonb;
ALTER TABLE calendar_accounts ADD COLUMN read_check jsonb;
ALTER TABLE inbox_preferences ADD COLUMN read_check jsonb;
GRANT UPDATE(read_check) ON inbox_preferences TO lumen_app;
