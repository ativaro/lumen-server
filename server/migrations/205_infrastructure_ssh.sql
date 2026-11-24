-- Infrastructure app, step 2 (still read only). Additive: a system is reached over its remote
-- MCP connection or over SSH, has a Notes collection, and guides (notes of that collection) can be
-- approved. No secret is stored here: `ssh` names the access the code runtime keeps.
ALTER TABLE infrastructure_systems
 ALTER COLUMN connection_id DROP NOT NULL,
 -- {"access":"infra-…","hostname":…,"port":…,"user":…,"fingerprint":"SHA256:…"}
 ADD COLUMN ssh jsonb,
 ADD COLUMN collection text NOT NULL DEFAULT '' CHECK(length(collection)<=512),
 ADD COLUMN locked boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT infrastructure_systems_access CHECK((connection_id IS NULL)<>(ssh IS NULL));

-- An approval is the owner's explicit act for exactly one content of a note: its revision, the
-- hash of its title and text, and the commands read from that text. The note itself stays in Notes.
CREATE TABLE infrastructure_guides (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 note_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 revision bigint NOT NULL,
 hash text NOT NULL CHECK(length(hash)=64),
 commands jsonb NOT NULL,
 approved timestamptz NOT NULL DEFAULT now(),
 UNIQUE(system_id,note_id)
);
ALTER TABLE infrastructure_guides ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_guides ON infrastructure_guides
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_guides TO lumen_app;
