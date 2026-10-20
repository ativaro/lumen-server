CREATE TABLE desktop_app_logins (
 token_hash text PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 device_id uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
 challenge text NOT NULL,
 origin text NOT NULL,
 permissions_revision integer NOT NULL,
 expires timestamptz NOT NULL DEFAULT now()+interval '30 seconds',
 consumed boolean NOT NULL DEFAULT false,
 session_hash text UNIQUE REFERENCES sessions(token_hash) ON DELETE SET NULL
);
CREATE INDEX desktop_app_logins_device ON desktop_app_logins(device_id);
CREATE INDEX desktop_app_logins_expiry ON desktop_app_logins(expires);
REVOKE ALL ON desktop_app_logins FROM PUBLIC, lumen_app;
