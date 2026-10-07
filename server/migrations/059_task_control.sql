ALTER TABLE tasks ADD COLUMN rerun_of uuid REFERENCES tasks(id);
ALTER TABLE tasks ADD COLUMN history_snapshot jsonb NOT NULL DEFAULT '[]';
ALTER TABLE tasks ADD COLUMN manual_run boolean NOT NULL DEFAULT false;
CREATE INDEX tasks_rerun ON tasks(rerun_of) WHERE rerun_of IS NOT NULL;
