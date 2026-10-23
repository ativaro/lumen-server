ALTER TABLE device_pairings ADD COLUMN target_device_id uuid REFERENCES devices(id);
ALTER TABLE device_pairings ADD COLUMN target_revision integer;
ALTER TABLE mobile_logins ADD COLUMN target_device_id uuid REFERENCES devices(id);
ALTER TABLE mobile_logins ADD COLUMN target_revision integer;
CREATE INDEX device_pairings_reconnect ON device_pairings(target_device_id) WHERE state='pending';
CREATE INDEX mobile_logins_reconnect ON mobile_logins(target_device_id) WHERE NOT consumed;
