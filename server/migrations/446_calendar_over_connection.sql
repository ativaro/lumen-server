-- A calendar account that reaches its provider through one of the person's own service connections
-- (rust/src/calendar_google.rs). Only a new, empty column.
ALTER TABLE calendar_accounts ADD COLUMN service_id uuid REFERENCES service_access(id);
