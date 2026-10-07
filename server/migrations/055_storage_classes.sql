CREATE TABLE storage_targets (
 id text PRIMARY KEY, name text NOT NULL, kind text NOT NULL CHECK(kind IN ('local','filesystem','s3','rest')),
 config_cipher text NOT NULL DEFAULT '', checked_at timestamptz, created timestamptz NOT NULL DEFAULT now()
);
INSERT INTO storage_targets(id,name,kind,checked_at) VALUES
 ('local-data','Lokaler Dateispeicher','local',now()),('local-backup','Lokaler Sicherungsspeicher','rest',now());
CREATE TABLE storage_classes (
 name text PRIMARY KEY CHECK(name IN ('data','backup')),
 target_id text NOT NULL REFERENCES storage_targets(id)
);
INSERT INTO storage_classes VALUES ('data','local-data'),('backup','local-backup');
ALTER TABLE files ADD COLUMN storage_target text NOT NULL DEFAULT 'local-data' REFERENCES storage_targets(id);
ALTER TABLE devices ADD COLUMN backup_target text NOT NULL DEFAULT 'local-backup' REFERENCES storage_targets(id);
CREATE TABLE storage_backup_objects (
 device_id uuid NOT NULL REFERENCES devices(id), path text NOT NULL,
 size bigint NOT NULL CHECK(size>=0), sha256 text NOT NULL,
 PRIMARY KEY(device_id,path)
);
CREATE INDEX files_storage_target ON files(storage_target);
-- Server administration only; no grants to lumen_app. File/workspace RLS stays unchanged.
