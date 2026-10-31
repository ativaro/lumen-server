-- The same bounded global association lookup as before, without per-read role switches.
-- IDs are used only by the existing result-reader guard; this grants no content access.
CREATE FUNCTION lumen_file_task_bindings(identity uuid) RETURNS TABLE(id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH candidates AS (
  (SELECT t.id FROM tasks t WHERE t.artifact_id=identity LIMIT 2)
  UNION
  (SELECT DISTINCT t.id FROM tasks t JOIN handoffs h ON h.task_id=t.id WHERE h.artifact_id=identity LIMIT 2)
  UNION
  (SELECT j.task_id AS id FROM compose_pdf_jobs j WHERE j.input_id=identity OR j.output_id=identity LIMIT 2)
 )
 SELECT candidates.id FROM candidates LIMIT 2
$$;
REVOKE ALL ON FUNCTION lumen_file_task_bindings(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_file_task_bindings(uuid) TO lumen_app;
