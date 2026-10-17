CREATE TABLE code_block_runs (
 id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id),
 entry_id uuid NOT NULL REFERENCES code_library(id) ON DELETE CASCADE,
 entry_revision integer NOT NULL, revision integer NOT NULL DEFAULT 1,
 idempotency_key text NOT NULL CHECK(length(idempotency_key)<=80),
 testing boolean NOT NULL, state text NOT NULL DEFAULT 'running',
 cursor integer NOT NULL DEFAULT 0, value jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(owner_id,entry_id,idempotency_key)
);
ALTER TABLE code_block_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_block_runs_private ON code_block_runs FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
 SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.owner_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON code_block_runs TO lumen_app;
CREATE INDEX code_block_runs_recent ON code_block_runs(owner_id,entry_id,created DESC);
