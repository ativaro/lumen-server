ALTER TABLE vault_use_requests ADD COLUMN task_id uuid REFERENCES tasks(id) ON DELETE CASCADE;
ALTER TABLE vault_use_requests ADD COLUMN task_generation integer CHECK(task_generation>0);
ALTER TABLE vault_use_requests ADD CONSTRAINT vault_use_task_binding
 CHECK((task_id IS NULL)=(task_generation IS NULL));
CREATE INDEX vault_use_task ON vault_use_requests(task_id) WHERE task_id IS NOT NULL;

-- Historical requests have no provable task binding. Keep their receipts, but
-- require a new proposal rather than approving a pending unbound request.
UPDATE vault_use_requests SET state='declined' WHERE state='pending' AND task_id IS NULL;
