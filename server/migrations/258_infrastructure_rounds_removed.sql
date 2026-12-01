-- Infrastructure app: the rounds go. Work over several systems (a check of a group or of all
-- systems, patching, the update a Herstellermeldung names, a guide, a schedule, the window of a
-- Dauerfreigabe) is one task whose request names its systems; `infrastructure_tasks.systems` keeps
-- them. The run the window of a Dauerfreigabe began is marked at the task itself (`standing_id`,
-- written by the server alone when the window begins it): only that run acts under it. Nothing is
-- carried over: the migration stops if a round was kept (also one of a Dauerfreigabe, `standing_id`,
-- or of a Herstellermeldung) and names the table. The tables are locked first, so that no round
-- begins between the check and the drop.
LOCK TABLE infrastructure_advisory_rounds, infrastructure_rounds IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE found text;
BEGIN
 SELECT string_agg(part,', ') INTO found FROM (
  SELECT 'infrastructure_rounds: '||count(*) AS part FROM infrastructure_rounds HAVING count(*)>0
  UNION ALL SELECT 'infrastructure_advisory_rounds: '||count(*) FROM infrastructure_advisory_rounds HAVING count(*)>0
 ) rows;
 IF found IS NOT NULL THEN
  RAISE EXCEPTION 'Migration 258 (Runden weg) bricht ab, es gibt noch Runden: %. Nichts wurde geändert. Die Runden entfallen ohne Datenübernahme (auch Runden einer Dauerfreigabe und einer Herstellermeldung); diese Zeilen zuerst klären.', found;
 END IF;
END $$;
DROP TABLE infrastructure_advisory_rounds;
DROP TABLE infrastructure_rounds;
ALTER TABLE infrastructure_tasks ADD COLUMN standing_id uuid REFERENCES infrastructure_standing(id) ON DELETE SET NULL;
