-- Routines keep no findings any more (user decision of 01.12.2026): a routine run is an ordinary run, its
-- answer is its result and is shown with the run, and whether the person is told is the model's decision
-- (`lumen_notification_send`). Nothing is rewritten or carried over: where a finding is kept, this migration
-- stops, names the table and changes nothing; whether such rows are dropped is the person's decision. The table
-- is locked first, so that no finding appears between the check and the drop.
LOCK TABLE routine_findings IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE found bigint;
BEGIN
 SELECT count(*) INTO found FROM routine_findings;
 IF found>0 THEN
  RAISE EXCEPTION 'Migration 267 (Funde weg) bricht ab, es gibt noch Funde: routine_findings: %. Nichts wurde geändert. Die Funde entfallen ohne Datenübernahme; diese Zeilen zuerst klären.', found;
 END IF;
END $$;
DROP TABLE routine_findings;
