-- Personal observations reuse the watcher, without manufacturing a project.
-- Existing rows, source references and access grants are unchanged.
ALTER TABLE routines DROP CONSTRAINT routines_project_identity;
ALTER TABLE routines ADD CONSTRAINT routines_project_identity
 CHECK(project_item_id IS NULL OR project_id IS NOT NULL);
