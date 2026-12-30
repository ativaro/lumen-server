-- Recovery, handoff, dispatch and waiting all look at outstanding tasks.
-- Include expired leases of finished jobs too: their scratch still needs cleaning.
CREATE INDEX tasks_clock ON tasks(state, lease_until)
 WHERE state NOT IN ('completed','failed','cancelled','interrupted') OR lease_until IS NOT NULL;
