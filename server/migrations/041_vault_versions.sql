CREATE TABLE vault_versions (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
 parent uuid, current boolean NOT NULL DEFAULT false,
 sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
 data bytea NOT NULL CHECK (octet_length(data) BETWEEN 12 AND 67108864),
 created timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX vault_current ON vault_versions(user_id) WHERE current;
CREATE INDEX vault_owner_created ON vault_versions(user_id,created DESC);
ALTER TABLE vault_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY vault_owner ON vault_versions USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON vault_versions TO lumen_app;
