ALTER TABLE devices ADD COLUMN memory_synced_at timestamptz;
ALTER TABLE devices ADD COLUMN memory_synced_version text;
ALTER TABLE devices ADD COLUMN memory_synced_count integer NOT NULL DEFAULT 0;
