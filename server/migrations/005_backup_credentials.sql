ALTER TABLE devices ADD COLUMN backup_hash text UNIQUE;
ALTER TABLE tasks ADD COLUMN expires timestamptz NOT NULL DEFAULT now()+interval '24 hours';
