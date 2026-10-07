ALTER TABLE tasks ADD COLUMN service_refs jsonb NOT NULL DEFAULT '[]';
ALTER TABLE service_calls ADD COLUMN task_id uuid REFERENCES tasks(id);
ALTER TABLE service_calls ADD COLUMN task_generation integer;
CREATE INDEX service_calls_task ON service_calls(task_id) WHERE task_id IS NOT NULL;
