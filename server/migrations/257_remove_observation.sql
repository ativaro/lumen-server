-- The run kind „Beobachtung / Mitdenken“ is gone (user decision of 01.12.2026): no snapshot, no
-- comparison run, no review time, no proposals of its own. Nothing is rewritten: where an account
-- still holds such data this migration stops, so that nothing is dropped unseen.
-- The tables are locked first, so that no row of the removed data appears between the check and the drop.
LOCK TABLE routines, tasks, routine_findings IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
 IF EXISTS(SELECT 1 FROM routines WHERE watch_project) THEN
  RAISE EXCEPTION 'Migration 257: es gibt noch Routinen mit watch_project (Beobachtung). Erst sichern oder löschen, dann erneut migrieren.';
 END IF;
 IF EXISTS(SELECT 1 FROM routines WHERE next_review_at IS NOT NULL OR preparation<>'{}'::jsonb) THEN
  RAISE EXCEPTION 'Migration 257: es gibt noch Routinen mit Wiedervorlage (next_review_at) oder Vorbereitungsfreigabe (preparation).';
 END IF;
 IF EXISTS(SELECT 1 FROM tasks WHERE watch_review_at IS NOT NULL
   OR (watch_snapshot IS NOT NULL AND watch_snapshot NOT IN ('null'::jsonb,'{}'::jsonb))) THEN
  RAISE EXCEPTION 'Migration 257: es gibt noch Aufträge mit watch_snapshot oder watch_review_at (Beobachtungsläufe).';
 END IF;
 IF EXISTS(SELECT 1 FROM routine_findings WHERE task_id IS NOT NULL OR evidence<>'[]'::jsonb
   OR next_step<>'' OR feedback<>'open' OR snoozed_until IS NOT NULL) THEN
  RAISE EXCEPTION 'Migration 257: es gibt noch Beobachtungs-Vorschläge in routine_findings (Belege, Rückmeldung oder Zurückstellung).';
 END IF;
END $$;

-- The index routines_project_watch goes with its column. The project check of migration 105 named watch_project
-- as well and would be dropped with it; it stays for project runs without that term.
ALTER TABLE routines DROP CONSTRAINT routines_project_identity;
ALTER TABLE routines DROP COLUMN watch_project, DROP COLUMN next_review_at, DROP COLUMN preparation;
ALTER TABLE routines ADD CONSTRAINT routines_project_identity CHECK(project_item_id IS NULL OR project_id IS NOT NULL);
ALTER TABLE tasks DROP COLUMN watch_snapshot, DROP COLUMN watch_review_at;
-- Findings of ordinary routines stay; only what the proposals of an observation carried goes.
ALTER TABLE routine_findings DROP COLUMN evidence, DROP COLUMN next_step, DROP COLUMN task_id,
 DROP COLUMN feedback, DROP COLUMN snoozed_until, DROP COLUMN revision;
