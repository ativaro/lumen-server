ALTER TABLE project_items ADD COLUMN due date;
ALTER TABLE project_items ADD CONSTRAINT project_item_due_task
 CHECK(due IS NULL OR kind NOT IN ('project','initiative'));

-- State and its timestamp are public project metadata, never the task result.
DROP FUNCTION lumen_project_run_states(uuid);
CREATE FUNCTION lumen_project_run_states(p uuid) RETURNS TABLE(item_id uuid,id uuid,state text,updated timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT DISTINCT ON (r.item_id) r.item_id,t.id,t.state,t.updated FROM project_runs r JOIN tasks t ON t.id=r.task_id
 WHERE r.project_id=p AND lumen_collection_role(p) IS NOT NULL
 ORDER BY r.item_id,t.created DESC,t.id DESC
$$;
REVOKE ALL ON FUNCTION lumen_project_run_states(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_project_run_states(uuid) TO lumen_app;
