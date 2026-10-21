CREATE INDEX tasks_artifact_read_idx ON tasks(artifact_id) WHERE artifact_id IS NOT NULL;
CREATE INDEX handoffs_artifact_read_idx ON handoffs(artifact_id) WHERE artifact_id IS NOT NULL;
