ALTER TABLE routines ADD COLUMN watch_project boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX routines_project_watch ON routines(user_id,workspace_id) WHERE watch_project;
ALTER TABLE tasks ADD COLUMN watch_snapshot jsonb;
ALTER TABLE routine_findings ADD COLUMN evidence jsonb NOT NULL DEFAULT '[]';
ALTER TABLE routine_findings ADD COLUMN next_step text NOT NULL DEFAULT '';
ALTER TABLE routine_findings ADD COLUMN task_id uuid REFERENCES tasks(id);
ALTER TABLE routine_findings ADD COLUMN feedback text NOT NULL DEFAULT 'open'
 CHECK(feedback IN ('open','done','dismissed'));
ALTER TABLE routine_findings ADD COLUMN snoozed_until timestamptz;
ALTER TABLE routine_findings ADD COLUMN revision integer NOT NULL DEFAULT 1;
