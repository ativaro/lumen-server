ALTER TABLE routines ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN routine_revision integer;
UPDATE tasks SET routine_revision=1 WHERE routine_id IS NOT NULL;
