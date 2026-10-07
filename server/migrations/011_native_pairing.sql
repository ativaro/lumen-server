CREATE TABLE device_pairings (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name text NOT NULL,
 code_hash text NOT NULL,
 expires timestamptz NOT NULL DEFAULT now()+interval '5 minutes',
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','connected','declined')),
 device_id uuid REFERENCES devices(id)
);
CREATE INDEX device_pairings_owner ON device_pairings(user_id);
