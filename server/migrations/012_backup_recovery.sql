ALTER TABLE devices ADD COLUMN backup_run uuid;
ALTER TABLE devices ADD COLUMN backup_state text NOT NULL DEFAULT 'idle';
ALTER TABLE devices ADD COLUMN backup_operation text NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN backup_seen timestamptz;
ALTER TABLE devices ADD COLUMN backup_error text NOT NULL DEFAULT '';
ALTER TABLE devices ADD COLUMN last_check timestamptz;
ALTER TABLE devices ADD COLUMN last_restore timestamptz;
CREATE TABLE backup_recovery (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
 source_device uuid NOT NULL REFERENCES devices(id), target_device uuid NOT NULL REFERENCES devices(id),
 token_hash text UNIQUE NOT NULL, token_cipher text NOT NULL,
 expires timestamptz NOT NULL, revoked boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now(), CHECK(source_device<>target_device)
);
CREATE INDEX backup_recovery_target ON backup_recovery(target_device);
