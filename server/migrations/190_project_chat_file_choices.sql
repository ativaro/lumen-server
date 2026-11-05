-- The initial inventory is metadata only, separate from explicitly selected sources.
ALTER TABLE project_chat_contexts ADD COLUMN initial_files jsonb CHECK(jsonb_typeof(initial_files)='object');
CREATE TABLE project_chat_file_choices (
 conversation_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 actor_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 file_id uuid NOT NULL, revision integer NOT NULL CHECK(revision>0),
 choice text NOT NULL CHECK(choice IN ('later','skip','include')),
 PRIMARY KEY(conversation_id, actor_id, file_id, revision)
);
ALTER TABLE project_chat_file_choices ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_choices ON project_chat_file_choices
 USING(actor_id=lumen_uid()) WITH CHECK(actor_id=lumen_uid() AND EXISTS (
 SELECT 1 FROM project_chat_contexts p JOIN tasks t ON t.id=p.task_id
 WHERE t.id=project_chat_file_choices.conversation_id AND t.actor_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE ON project_chat_file_choices TO lumen_app;
