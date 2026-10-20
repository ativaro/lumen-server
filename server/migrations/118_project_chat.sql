-- An explicit project conversation is a context boundary, not a new access grant.
CREATE TABLE project_chat_contexts (
 task_id uuid PRIMARY KEY REFERENCES tasks(id),
 project_id uuid NOT NULL REFERENCES project_collections(id),
 project_revision integer NOT NULL CHECK(project_revision>=1),
 metadata jsonb NOT NULL, sources jsonb NOT NULL CHECK(jsonb_typeof(sources)='array'),
 selected boolean NOT NULL DEFAULT false
);
ALTER TABLE project_chat_contexts ENABLE ROW LEVEL SECURITY;
CREATE POLICY readable ON project_chat_contexts FOR SELECT
 USING(EXISTS(SELECT 1 FROM tasks WHERE id=task_id));
CREATE POLICY writable ON project_chat_contexts FOR INSERT
 WITH CHECK(EXISTS(SELECT 1 FROM tasks WHERE id=task_id AND actor_id=lumen_uid())
 AND lumen_collection_role(project_id) IS NOT NULL);
GRANT SELECT,INSERT ON project_chat_contexts TO lumen_app;
