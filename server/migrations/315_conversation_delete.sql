-- Deletion is distinct from dismissing a task in diagnostics. The constant default adds
-- metadata only; no existing conversation, memory or file is rewritten.
ALTER TABLE tasks ADD COLUMN conversation_deleted boolean NOT NULL DEFAULT false;

-- All notification readers (including the center and its search) omit a removed
-- conversation. Keep the notification rows and saved material unchanged.
CREATE POLICY conversation_visible ON notifications AS RESTRICTIVE FOR SELECT
 USING (NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id=notifications.task_id AND t.conversation_deleted));

CREATE POLICY conversation_visible ON project_collection_links AS RESTRICTIVE FOR SELECT
 USING (kind<>'conversation' OR NOT EXISTS
   (SELECT 1 FROM tasks t WHERE t.id=project_collection_links.resource_id AND t.conversation_deleted));
