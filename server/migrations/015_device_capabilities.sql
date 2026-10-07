ALTER TABLE devices ADD COLUMN capabilities text[] NOT NULL DEFAULT ARRAY['backup','tasks','artifacts','memory','notifications','desktop'];
ALTER TABLE devices ADD COLUMN protocol integer NOT NULL DEFAULT 1 CHECK(protocol=1);
ALTER TABLE device_pairings ADD COLUMN capabilities text[] NOT NULL DEFAULT ARRAY['backup','tasks','artifacts','memory','notifications','desktop'];
