-- New immutable results; existing conversations and source data are untouched.
CREATE TABLE project_outputs (
 task_id uuid NOT NULL REFERENCES tasks(id),
 generation integer NOT NULL CHECK(generation>=1),
 document jsonb NOT NULL CHECK(jsonb_typeof(document)='object' AND octet_length(document::text)<=1048576),
 PRIMARY KEY(task_id,generation)
);
ALTER TABLE project_outputs ENABLE ROW LEVEL SECURITY;
CREATE POLICY readable ON project_outputs FOR SELECT
 USING(EXISTS(SELECT 1 FROM tasks WHERE id=task_id AND generation=project_outputs.generation));
CREATE POLICY writable ON project_outputs FOR INSERT
 WITH CHECK(EXISTS(SELECT 1 FROM tasks WHERE id=task_id AND actor_id=lumen_uid() AND generation=project_outputs.generation));
GRANT SELECT,INSERT ON project_outputs TO lumen_app;
