-- Infrastructure app, block 2g (second stage). Außenposten: a small Lumen program in another network
-- (`lumen-outpost`) connects to the server from inside, with its own key, and runs there what the
-- server sends: reading lines, and changing lines only with the plan a yes was given for. A system
-- stands either directly reachable (no outpost) or at one outpost. The outpost keeps only its own
-- keys; the server keeps the hash of its token and the public half of its SSH key, which is entered
-- on the systems at its site. Revoked, it is never taken again. Additive: two new tables (outposts and
-- the jobs waiting for one) and a new column that stays empty for every existing system, which stays direct.
CREATE TABLE infrastructure_outposts (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 80),
 token_hash text NOT NULL CHECK(length(token_hash) BETWEEN 1 AND 128),
 -- The outpost's SSH key as it showed it at its first connection; another one later is refused.
 public_key text NOT NULL DEFAULT '' CHECK(length(public_key)<=600),
 version text NOT NULL DEFAULT '' CHECK(length(version)<=40),
 created timestamptz NOT NULL DEFAULT now(),
 created_name text NOT NULL DEFAULT '' CHECK(length(created_name)<=200),
 seen timestamptz,
 revoked timestamptz,
 revoked_name text NOT NULL DEFAULT '' CHECK(length(revoked_name)<=200),
 UNIQUE(user_id,name)
);
ALTER TABLE infrastructure_outposts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_outposts ON infrastructure_outposts
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON infrastructure_outposts TO lumen_app;

-- Where a system stands: NULL is direct, otherwise the outpost that reaches it.
ALTER TABLE infrastructure_systems ADD COLUMN outpost_id uuid REFERENCES infrastructure_outposts(id);
CREATE INDEX infrastructure_systems_outpost ON infrastructure_systems(outpost_id) WHERE outpost_id IS NOT NULL;

-- The jobs for an outpost, between the process that sends one (the API or the worker) and the
-- outpost's poll: a line, its target, the pinned host key and, for a changing line, its plan; never
-- a credential (the outpost reaches the systems with its own key). A job lives only as long as the
-- call that waits for its answer; that call removes it.
CREATE TABLE infrastructure_outpost_jobs (
 id uuid PRIMARY KEY,
 outpost_id uuid NOT NULL REFERENCES infrastructure_outposts(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 job jsonb NOT NULL,
 state text NOT NULL DEFAULT 'waiting' CHECK(state IN ('waiting','taken','done')),
 answer jsonb,
 created timestamptz NOT NULL DEFAULT clock_timestamp(),
 taken timestamptz
);
CREATE INDEX infrastructure_outpost_jobs_waiting ON infrastructure_outpost_jobs(outpost_id,created) WHERE state='waiting';
ALTER TABLE infrastructure_outpost_jobs ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_outpost_jobs ON infrastructure_outpost_jobs
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_outpost_jobs TO lumen_app;
