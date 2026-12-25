-- Which of her MCP connections suggests addresses while she writes (rust/src/inbox_recipients.rs). Only a new, empty
-- column beside the preferences' payload, so that a server without it still reads them.
ALTER TABLE inbox_preferences ADD COLUMN contact_service_id uuid REFERENCES service_access(id);
GRANT UPDATE(contact_service_id) ON inbox_preferences TO lumen_app;
