-- User-selected calculation inputs are separate from immutable source editions.
CREATE TABLE project_output_settings (
    task_id uuid NOT NULL,
    generation integer NOT NULL,
    inputs jsonb NOT NULL CHECK (jsonb_typeof(inputs) = 'array' AND jsonb_array_length(inputs) BETWEEN 1 AND 12),
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (task_id,generation) REFERENCES project_outputs(task_id,generation) ON DELETE CASCADE,
    PRIMARY KEY (task_id,generation,inputs)
);
ALTER TABLE project_output_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_settings ON project_output_settings FOR ALL
 USING (EXISTS (SELECT 1 FROM tasks t WHERE t.id=task_id AND t.generation=project_output_settings.generation AND t.actor_id=lumen_uid()))
 WITH CHECK (EXISTS (SELECT 1 FROM tasks t WHERE t.id=task_id AND t.generation=project_output_settings.generation AND t.actor_id=lumen_uid()));
GRANT SELECT, INSERT ON project_output_settings TO lumen_app;
