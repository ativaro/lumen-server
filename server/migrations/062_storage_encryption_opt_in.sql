ALTER TABLE storage_targets ADD COLUMN encryption_enabled boolean NOT NULL DEFAULT false;
-- Existing object headers remain authoritative; disabling never decrypts stored objects.
