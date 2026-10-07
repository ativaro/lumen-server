ALTER TABLE tasks ADD COLUMN artifact_id uuid REFERENCES files(id);
