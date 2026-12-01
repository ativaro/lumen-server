-- Who began a task: the person, or a program in her name (a message, a repeat, a follow-up, MCP, the command line), or
-- Lumen on its own (a clock, an event, a wake, a routine). Written once, where the task is created
-- (`task_create::mark`), from the one `Start` of the caller. The standard lists of tasks and conversations
-- (`task_read::listed!`) leave out a finished run that Lumen began on its own and that did not reach her. Every
-- existing task reads as asked, so it stays listed: no row is rewritten (a constant default is metadata only; the
-- ALTER takes ACCESS EXCLUSIVE on `tasks` for an instant, after the running statements on it have ended).
ALTER TABLE tasks ADD COLUMN asked boolean NOT NULL DEFAULT true;
-- The condition asks for each run whether a notice or an open proposal names it. Indexes only (the build blocks
-- writes to these two tables for its short duration); no row is read, written or moved.
CREATE INDEX notifications_task ON notifications(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX proposals_task ON proposals(task_id);
