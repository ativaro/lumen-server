-- Last start and history, and the busy check on every tick, even after years of completed runs.
CREATE INDEX tasks_routine_recent ON tasks (routine_id, created DESC, id DESC) WHERE routine_id IS NOT NULL;
CREATE INDEX tasks_routine_active ON tasks (routine_id)
 WHERE routine_id IS NOT NULL AND state IN ('queued','running','waiting_approval','waiting_device','pause_requested');
