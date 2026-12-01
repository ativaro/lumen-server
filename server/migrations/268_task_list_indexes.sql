-- The standard lists of tasks and conversations (`task_read::listed!`) ask for each run whether a notice, an open
-- proposal or a step of its own names it, and for the first task its person watched. Indexes only: no row is read,
-- written or moved.
CREATE INDEX notifications_task ON notifications(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX proposals_task ON proposals(task_id);
CREATE INDEX tasks_watched ON tasks(actor_id,created) WHERE watched;
