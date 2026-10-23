CREATE TABLE backup_snapshots (
 device_id uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
 snapshot_id text NOT NULL CHECK(snapshot_id ~ '^[a-f0-9]{64}$'),
 captured_at timestamptz NOT NULL,
 logical_bytes bigint CHECK(logical_bytes >= 0),
 files bigint CHECK(files >= 0),
 reported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 reported_by uuid REFERENCES devices(id) ON DELETE SET NULL,
 checked_at timestamptz,
 label text NOT NULL DEFAULT '',
 pinned boolean NOT NULL DEFAULT false,
 PRIMARY KEY(device_id,snapshot_id)
);
CREATE INDEX backup_snapshots_time ON backup_snapshots(captured_at DESC,device_id,snapshot_id);
CREATE TABLE backup_activity (
 run uuid PRIMARY KEY,
 device_id uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
 target_device uuid REFERENCES devices(id) ON DELETE SET NULL,
 operation text NOT NULL CHECK(operation IN ('backup','check','restore')),
 state text NOT NULL CHECK(state IN ('running','completed','failed','cancelled')),
 full_check boolean NOT NULL DEFAULT false,
 verification_started timestamptz,
 error text NOT NULL DEFAULT '',
 started timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX backup_activity_device ON backup_activity(device_id,started DESC);
REVOKE ALL ON backup_snapshots,backup_activity FROM PUBLIC,lumen_app;
ALTER TABLE backup_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE backup_activity ENABLE ROW LEVEL SECURITY;
