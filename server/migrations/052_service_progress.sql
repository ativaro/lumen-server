ALTER TABLE desktop_actions ADD COLUMN progress jsonb;
ALTER TABLE desktop_actions ADD CONSTRAINT service_progress_only CHECK (
 progress IS NULL OR (app='management' AND management->>'operation'='services'
 AND octet_length(progress::text)<=4096)
);
