ALTER TABLE devices ADD COLUMN inventory jsonb;
ALTER TABLE devices ADD COLUMN inventory_seen timestamptz;
CREATE TABLE device_groups (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 90),
 devices uuid[] NOT NULL CHECK(cardinality(devices) BETWEEN 1 AND 20),
 updated timestamptz NOT NULL DEFAULT now(), UNIQUE(user_id,name)
);
