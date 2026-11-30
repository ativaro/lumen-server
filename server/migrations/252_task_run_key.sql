-- A tool call proves its run (running, this generation) and keeps that proof for its whole
-- transaction with a key lock on the task row (FOR KEY SHARE). This index makes generation and
-- state key columns of a task: PostgreSQL takes the full row lock for every UPDATE that changes
-- one of them, so a stop, a completion, a takeover or an interruption waits for an open call as
-- before. Lease renewal, progress and trace change no key column and no longer wait.
-- Additive: no row changes, and id alone is already unique.
CREATE UNIQUE INDEX tasks_run_key ON tasks(id,generation,state);
