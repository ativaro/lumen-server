ALTER TABLE mail_accounts ADD COLUMN preferences jsonb NOT NULL DEFAULT '{}';
ALTER TABLE mail_accounts ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE mail_accounts ADD COLUMN checked_at timestamptz;
ALTER TABLE mail_accounts ADD COLUMN connection_error boolean NOT NULL DEFAULT false;
GRANT UPDATE(preferences,revision,checked_at,connection_error) ON mail_accounts TO lumen_app;
