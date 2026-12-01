-- One run path (decision of 01.12.2026): the prepared routines (Morgen- and Abendüberblick,
-- Wachdienst, Vorhaben) and the three routine kinds without a model (summary, backup_check,
-- household_check) are gone. A routine is its text and its start. This removes their tables,
-- columns and indexes. No row is rewritten: where such data exists the migration stops, and the
-- person decides what happens to it.
-- The tables are locked first, so that no row of the removed data appears between the check and the drop.
LOCK TABLE initiative_work, initiative_proposals, day_watch_looks, routines IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE found text;
BEGIN
 SELECT string_agg(part,', ') INTO found FROM (
  SELECT 'initiative_work: '||count(*) AS part FROM initiative_work HAVING count(*)>0
  UNION ALL SELECT 'initiative_proposals: '||count(*) FROM initiative_proposals HAVING count(*)>0
  UNION ALL SELECT 'day_watch_looks: '||count(*) FROM day_watch_looks HAVING count(*)>0
  UNION ALL SELECT 'routines mit Vorlage ('||string_agg(DISTINCT template,'/')||'): '||count(*) FROM routines WHERE template<>'' HAVING count(*)>0
  UNION ALL SELECT 'routines mit fester Art ('||string_agg(DISTINCT kind,'/')||'): '||count(*) FROM routines WHERE kind<>'assistant' HAVING count(*)>0
 ) rows;
 IF found IS NOT NULL THEN
  RAISE EXCEPTION 'Migration 256 (Vorlagen weg) bricht ab, es gibt noch Daten der entfernten Sonderwege: %. Nichts wurde geändert. Diese Zeilen zuerst bewusst entfernen oder als Routine mit Auftragstext neu anlegen.', found;
 END IF;
END $$;

DROP TABLE initiative_proposals;
DROP TABLE initiative_work;
DROP TABLE day_watch_looks;
DROP INDEX routines_one_morning_overview;
DROP INDEX routines_one_evening_overview;
DROP INDEX routines_one_day_watch;
DROP INDEX routines_one_initiative;
ALTER TABLE routines
 DROP CONSTRAINT routines_template_schedule,
 DROP CONSTRAINT routines_template_check,
 DROP COLUMN template,
 DROP COLUMN push_budget,
 ADD CONSTRAINT routines_kind_check CHECK(kind='assistant');
