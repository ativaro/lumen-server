-- Only new proposals that ask the person keep their proposing turn waiting.
ALTER TABLE infrastructure_proposals ADD COLUMN task_generation integer;
CREATE INDEX infrastructure_proposals_turn ON infrastructure_proposals(task_id,task_generation)
 WHERE task_generation IS NOT NULL;

-- Check the same outstanding work wherever a waiting task can be queued. In the
-- service settlement CTE the caller still sees its own old service row.
CREATE FUNCTION lumen_run_blocked(task uuid, settled_service uuid DEFAULT NULL)
RETURNS boolean LANGUAGE sql STABLE SECURITY INVOKER SET search_path=public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM service_calls WHERE task_id=task
               AND id IS DISTINCT FROM settled_service AND state IN ('pending','executing'))
     OR EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=task AND decision_state='pending')
     OR EXISTS(SELECT 1 FROM tasks WHERE delegated_by=task
               AND state NOT IN ('completed','failed','cancelled','interrupted'))
     OR EXISTS(SELECT 1 FROM infrastructure_proposals WHERE task_id=task
               AND task_generation IS NOT NULL AND state IN ('pending','executing'))
$$;
REVOKE ALL ON FUNCTION lumen_run_blocked(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_run_blocked(uuid,uuid) TO lumen_app;
