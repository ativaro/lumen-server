CREATE TABLE vault_catalogues (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 scope text NOT NULL CHECK(length(scope) BETWEEN 1 AND 50),
 version_id uuid NOT NULL,
 entries jsonb NOT NULL CHECK(jsonb_typeof(entries)='array' AND jsonb_array_length(entries)<=10000),
 updated timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(user_id,scope)
);
CREATE TABLE vault_use_requests (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 scope text NOT NULL, version_id uuid NOT NULL, entry_id text NOT NULL,
 title text NOT NULL, origin text NOT NULL, action jsonb NOT NULL, reason text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','executing','completed','declined','failed','uncertain')),
 created timestamptz NOT NULL DEFAULT now(), expires timestamptz NOT NULL DEFAULT now()+interval '10 minutes',
 result jsonb, started timestamptz,
 FOREIGN KEY(user_id,scope) REFERENCES vault_catalogues(user_id,scope) ON DELETE CASCADE
);
CREATE INDEX vault_use_owner ON vault_use_requests(user_id,created DESC);
ALTER TABLE vault_catalogues ENABLE ROW LEVEL SECURITY;
ALTER TABLE vault_use_requests ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_catalogue ON vault_catalogues USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
CREATE POLICY own_vault_use ON vault_use_requests USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON vault_catalogues,vault_use_requests TO lumen_app;
