CREATE TABLE code_block_triggers (
 entry_id uuid PRIMARY KEY REFERENCES code_library(id) ON DELETE CASCADE,
 owner_id uuid NOT NULL REFERENCES users(id),
 entry_revision integer NOT NULL CHECK(entry_revision>=1),
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1),
 enabled boolean NOT NULL DEFAULT false,
 test_run_id uuid REFERENCES code_block_runs(id) ON DELETE SET NULL,
 device_id uuid REFERENCES devices(id),
 next_run timestamptz, observed jsonb NOT NULL DEFAULT '{}'::jsonb,
 error text NOT NULL DEFAULT '', updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE code_block_triggers ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_block_triggers_private ON code_block_triggers FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
 SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.owner_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON code_block_triggers TO lumen_app;
CREATE INDEX code_block_triggers_due ON code_block_triggers(next_run) WHERE enabled;
