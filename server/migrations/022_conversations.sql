ALTER TABLE tasks ADD COLUMN parent_id uuid REFERENCES tasks(id);
ALTER TABLE tasks ADD COLUMN conversation_id uuid REFERENCES tasks(id);
UPDATE tasks SET conversation_id=id;
ALTER TABLE tasks ALTER COLUMN conversation_id SET NOT NULL;
CREATE UNIQUE INDEX tasks_one_reply ON tasks(parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX tasks_conversation ON tasks(conversation_id,created);
