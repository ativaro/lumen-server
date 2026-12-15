-- Project runs are gone (user decision of 08.12.2026): a project entry no longer runs or repeats; a repeating job
-- is an ordinary routine. The old code routine (a flow without version, kept in `routines.code_plan`) goes with
-- it. Nothing is rewritten or carried over: where any such row exists, this migration stops, names it and changes
-- nothing; whether such rows are dropped is the person's decision. The tables are locked first, so that no row
-- appears between the check and the drop.
-- `project_items.operation` and `interval_minutes` stay: the installed iPhone app cannot read a project without.
LOCK TABLE project_runs, project_items, routines, code_flow_receipts IN ACCESS EXCLUSIVE MODE;
LOCK TABLE code_library IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE found text;
BEGIN
 SELECT string_agg(name||': '||n, ', ') INTO found FROM (
  SELECT 'project_runs' AS name, count(*) AS n FROM project_runs
  UNION ALL SELECT 'project_items (research/analysis/automation)', count(*) FROM project_items WHERE kind IN ('research','analysis','automation')
  UNION ALL SELECT 'routines (project_item_id, project_id or code_plan)', count(*) FROM routines WHERE project_item_id IS NOT NULL OR project_id IS NOT NULL OR code_plan<>'{}'::jsonb
  UNION ALL SELECT 'code_flow_receipts', count(*) FROM code_flow_receipts
  UNION ALL SELECT 'code_library (flow without version)', count(*) FROM code_library WHERE kind='automation' AND coalesce(definition->>'flow','')<>'' AND coalesce((definition->>'flow')::jsonb->>'version','') NOT IN ('2','3')
 ) counted WHERE n>0;
 IF found IS NOT NULL THEN
  RAISE EXCEPTION 'Migration 322 (Projektläufe weg) bricht ab, es gibt noch Zeilen: %. Nichts wurde geändert. Sie entfallen ohne Datenübernahme; diese Zeilen zuerst klären.', found;
 END IF;
END $$;
DROP FUNCTION lumen_project_run_states(uuid);
DROP TABLE project_runs;
DROP TABLE code_flow_receipts;
DROP POLICY project_routines_read ON routines;
DROP POLICY project_routines_update ON routines;
DROP POLICY own_routines ON routines;
CREATE POLICY own_routines ON routines
 USING (user_id=lumen_uid() AND lumen_data_role(data_owner) IS NOT NULL)
 WITH CHECK (user_id=lumen_uid() AND lumen_data_role(data_owner) IN ('manager','editor'));
ALTER TABLE routines
 DROP CONSTRAINT routines_wake_check,
 DROP CONSTRAINT routines_project_identity,
 DROP CONSTRAINT routines_project_item,
 DROP COLUMN project_item_id,
 DROP COLUMN project_id,
 DROP COLUMN code_plan,
 DROP COLUMN last_fingerprint,
 ADD CONSTRAINT routines_wake_check CHECK(
  (origin='lumen' AND wake_conversation IS NOT NULL)
  OR (origin='person' AND wake_conversation IS NULL AND NOT once AND until IS NULL AND ended IS NULL AND chain='[]'::jsonb
   AND NOT after_foreign AND edited IS NULL AND resumed IS NULL AND pending='[]'::jsonb AND consumed='[]'::jsonb));
ALTER TABLE project_items
 DROP CONSTRAINT project_items_check,
 DROP CONSTRAINT project_items_kind_check,
 ADD CONSTRAINT project_items_kind_check CHECK(kind IN ('project','initiative','manual')),
 ADD CONSTRAINT project_items_check CHECK(
  (kind='project' AND id=project_id AND parent_id IS NULL)
  OR (kind='initiative' AND parent_id=project_id AND id<>project_id)
  OR (kind='manual' AND parent_id IS NOT NULL AND id<>project_id));
