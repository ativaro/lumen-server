CREATE TABLE desktop_actions (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
 device_id uuid NOT NULL REFERENCES devices(id), file_id uuid NOT NULL REFERENCES files(id),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','claimed','completed','declined','failed')),
 revision integer NOT NULL DEFAULT 1, expires timestamptz NOT NULL DEFAULT now()+interval '5 minutes',
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX desktop_actions_pending ON desktop_actions(device_id,created);
