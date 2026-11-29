-- The project page lists the conversations held in a project (project_chat_contexts.project_id) apart from
-- its sources. Additive index; no data changes.
CREATE INDEX project_chat_contexts_project ON project_chat_contexts(project_id);
