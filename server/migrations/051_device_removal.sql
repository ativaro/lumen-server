ALTER TABLE devices ADD COLUMN removed boolean NOT NULL DEFAULT false;
ALTER TABLE devices ADD CONSTRAINT removed_device_revoked CHECK (NOT removed OR revoked);
