-- A Vault consent belongs to the exact task run that proposed it. MCP renewals that start
-- in the browser carry no task, so the binding is optional but always complete. No foreign
-- key: deleting a task must not delete the user's Vault receipts; a missing task fails closed.
ALTER TABLE vault_use_requests ADD COLUMN task_id uuid;
ALTER TABLE vault_use_requests ADD COLUMN task_generation integer CHECK (task_generation > 0);
ALTER TABLE vault_use_requests ADD CONSTRAINT vault_use_task_binding
  CHECK ((task_id IS NULL) = (task_generation IS NULL));
CREATE INDEX vault_use_task ON vault_use_requests(task_id) WHERE task_id IS NOT NULL;

-- Pending model proposals from before the binding cannot prove their task: they need a new
-- proposal. Their rows and finished receipts stay.
UPDATE vault_use_requests SET state = 'declined'
  WHERE state = 'pending' AND task_id IS NULL AND action->>'kind' IS DISTINCT FROM 'mcp';
