ALTER TABLE calendar_accounts ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE calendar_accounts ADD COLUMN checked_at timestamptz;
ALTER TABLE calendar_accounts ADD COLUMN connection_error text NOT NULL DEFAULT '';
ALTER TABLE calendar_proposals ADD COLUMN detail text NOT NULL DEFAULT '';
