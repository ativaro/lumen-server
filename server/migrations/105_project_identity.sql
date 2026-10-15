-- Separate project identity and authorization from legacy storage boundaries.
-- Catch roots created since 102 without changing any original ID or attachment.
INSERT INTO project_collections(id,owner_id,title,notes,archived,revision,legacy_scope,created,updated)
 SELECT p.id,w.owner_id,p.title,p.notes,p.archived,greatest(p.revision,1),w.id,p.created,p.updated
 FROM project_items p JOIN workspaces w ON w.id=p.workspace_id WHERE p.kind='project'
 ON CONFLICT(id) DO NOTHING;
INSERT INTO project_collection_members(project_id,user_id,role)
 SELECT c.id,m.user_id,m.role FROM project_collections c JOIN memberships m ON m.workspace_id=c.legacy_scope
 ON CONFLICT(project_id,user_id) DO UPDATE SET role=excluded.role;
DELETE FROM project_collection_members m USING project_collections c
 WHERE m.project_id=c.id AND c.legacy_scope IS NOT NULL
 AND NOT EXISTS(SELECT 1 FROM memberships s WHERE s.workspace_id=c.legacy_scope AND s.user_id=m.user_id);
CREATE OR REPLACE FUNCTION lumen_collection_role(p uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN c.owner_id=lumen_uid() THEN 'manager' ELSE m.role END
 FROM project_collections c LEFT JOIN project_collection_members m ON m.project_id=c.id AND m.user_id=lumen_uid()
 JOIN users u ON u.id=lumen_uid() AND u.active WHERE c.id=p
$$;

ALTER TABLE routines DROP CONSTRAINT routines_project_item;
ALTER TABLE routines ADD COLUMN project_id uuid REFERENCES project_collections(id);
UPDATE routines SET project_id=workspace_id WHERE project_item_id IS NOT NULL OR watch_project;
ALTER TABLE project_items DROP CONSTRAINT project_items_workspace_id_fkey;
ALTER TABLE project_runs DROP CONSTRAINT project_runs_workspace_id_fkey;
ALTER TABLE project_items RENAME COLUMN workspace_id TO project_id;
ALTER TABLE project_runs RENAME COLUMN workspace_id TO project_id;
ALTER TABLE project_items ADD FOREIGN KEY(project_id) REFERENCES project_collections(id);
ALTER TABLE project_runs ADD FOREIGN KEY(project_id) REFERENCES project_collections(id);
ALTER TABLE routines ADD CONSTRAINT routines_project_item FOREIGN KEY(project_item_id,project_id) REFERENCES project_items(id,project_id);
DROP INDEX routines_project_watch;
CREATE UNIQUE INDEX routines_project_watch ON routines(user_id,project_id) WHERE watch_project;
ALTER TABLE routines ADD CONSTRAINT routines_project_identity CHECK((project_item_id IS NULL AND NOT watch_project) OR project_id IS NOT NULL);

ALTER POLICY project_items_read ON project_items USING(lumen_collection_role(project_id) IS NOT NULL);
ALTER POLICY project_items_insert ON project_items WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));
ALTER POLICY project_items_update ON project_items USING(lumen_collection_role(project_id) IN ('manager','editor')) WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));
ALTER POLICY project_runs_read ON project_runs USING(lumen_collection_role(project_id) IS NOT NULL);
ALTER POLICY project_runs_insert ON project_runs WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));
ALTER POLICY project_routines_read ON routines USING(project_id IS NOT NULL AND lumen_collection_role(project_id) IS NOT NULL);
ALTER POLICY project_routines_update ON routines USING(project_id IS NOT NULL AND lumen_collection_role(project_id) IN ('manager','editor')) WITH CHECK(project_id IS NOT NULL AND lumen_collection_role(project_id) IN ('manager','editor'));
ALTER POLICY own_routines ON routines USING(user_id=lumen_uid() AND lumen_role(workspace_id) IS NOT NULL AND (project_id IS NULL OR lumen_collection_role(project_id) IS NOT NULL)) WITH CHECK(user_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor') AND (project_id IS NULL OR lumen_collection_role(project_id) IN ('manager','editor')));

-- Project notifications have their own authorization; no storage is selected.
ALTER TABLE events ALTER COLUMN workspace_id DROP NOT NULL;
ALTER TABLE events ADD COLUMN project_id uuid REFERENCES project_collections(id);
ALTER TABLE events ADD CONSTRAINT event_destination CHECK((workspace_id IS NULL) <> (project_id IS NULL));
CREATE POLICY project_events_read ON events FOR SELECT USING(lumen_collection_role(project_id) IS NOT NULL);
CREATE POLICY project_events_insert ON events FOR INSERT WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));

-- Collaborators need the plan's execution state to prevent concurrent runs.
-- This does not grant access to the task's prompt, sources or result.
CREATE FUNCTION lumen_project_run_states(p uuid) RETURNS TABLE(item_id uuid,id uuid,state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT DISTINCT ON (r.item_id) r.item_id,t.id,t.state FROM project_runs r JOIN tasks t ON t.id=r.task_id
 WHERE r.project_id=p AND lumen_collection_role(p) IS NOT NULL
 ORDER BY r.item_id,t.created DESC,t.id DESC
$$;
REVOKE ALL ON FUNCTION lumen_project_run_states(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_project_run_states(uuid) TO lumen_app;
