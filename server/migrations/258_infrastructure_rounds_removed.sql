-- Infrastructure app: the rounds go. Work over several systems (a check of a group or of all
-- systems, patching, the update a Herstellermeldung names, a guide, a schedule, the window of a
-- Dauerfreigabe) is one task whose request names its systems; `infrastructure_tasks.systems` keeps
-- them. The run the window of a Dauerfreigabe began is marked at the task itself (`standing_id`,
-- written by the server alone when the window begins it): only that run acts under it. Nothing is
-- carried over: the migration stops if a round was kept (also one of a Dauerfreigabe, `standing_id`).
DO $$
BEGIN
 IF EXISTS(SELECT 1 FROM infrastructure_rounds) OR EXISTS(SELECT 1 FROM infrastructure_advisory_rounds) THEN
  RAISE EXCEPTION 'Migration 258 hält an: infrastructure_rounds oder infrastructure_advisory_rounds enthält Zeilen (auch Runden einer Dauerfreigabe, standing_id). Die Runden entfallen ohne Datenübernahme; diese Zeilen müssen vorher geklärt sein.';
 END IF;
END $$;
DROP TABLE infrastructure_advisory_rounds;
DROP TABLE infrastructure_rounds;
ALTER TABLE infrastructure_tasks ADD COLUMN standing_id uuid REFERENCES infrastructure_standing(id) ON DELETE SET NULL;
