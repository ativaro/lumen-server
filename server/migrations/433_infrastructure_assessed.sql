-- Laufarten `check` und `learn` entfallen: Ob ein Lauf ein System beurteilt hat, sagt seine eigene Meldung
-- „vollständig beurteilt“, nicht mehr die Art des Laufs. Die bisherigen Prüfungen bekommen ihre Meldungen aus
-- ihren Zeilen, und die Spalte `infrastructure_tasks.kind` fällt. Umgeschrieben werden nur diese Zeilen. Gälte
-- danach irgendein Befund anders als vorher, bricht die Migration ab, ohne etwas zu ändern.
LOCK TABLE infrastructure_tasks IN ACCESS EXCLUSIVE MODE;
CREATE TABLE infrastructure_assessed (
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 -- NULL: der ganze Bestand. Ohne Fremdschlüssel, wie infrastructure_tasks.system_id:
 -- „Zuletzt geprüft“ überlebt ein gelöschtes System.
 system_id uuid
);
CREATE UNIQUE INDEX infrastructure_assessed_once ON infrastructure_assessed
 (task_id, coalesce(system_id,'00000000-0000-0000-0000-000000000000'::uuid));
-- Jeder geltende Befund fragt nach den Meldungen seines Systems und des ganzen Bestands.
CREATE INDEX infrastructure_assessed_user ON infrastructure_assessed(user_id,system_id);
ALTER TABLE infrastructure_assessed ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_assessed ON infrastructure_assessed
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON infrastructure_assessed TO lumen_app;
INSERT INTO infrastructure_assessed(task_id,user_id,system_id)
SELECT DISTINCT i.task_id,i.user_id,s.id FROM infrastructure_tasks i
CROSS JOIN LATERAL (
 SELECT i.system_id AS id WHERE i.system_id IS NOT NULL
 UNION ALL SELECT unnest(i.systems)
 UNION ALL SELECT NULL::uuid WHERE i.system_id IS NULL AND cardinality(i.systems)=0
) s
WHERE i.kind='check';
DO $$
DECLARE different bigint;
BEGIN
 WITH entries AS (
  SELECT id,user_id,system_id,task_id,created FROM infrastructure_findings
  UNION ALL SELECT id,user_id,system_id,task_id,created FROM infrastructure_advisory_systems
 ), vorher AS (
  SELECT f.id FROM entries f WHERE f.created>=coalesce((SELECT max(t.created) FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id
    WHERE i.user_id=f.user_id AND i.kind='check' AND t.state='completed'
    AND (i.system_id IS NULL AND cardinality(i.systems)=0 OR i.system_id=f.system_id OR f.system_id=ANY(i.systems))),'-infinity'::timestamptz)
   AND NOT EXISTS(SELECT 1 FROM infrastructure_tasks i JOIN tasks t ON t.id=i.task_id WHERE i.task_id=f.task_id AND i.kind='check' AND t.state<>'completed')
 ), nachher AS (
  SELECT f.id FROM entries f WHERE f.created>=coalesce((SELECT max(t.created) FROM infrastructure_assessed a JOIN tasks t ON t.id=a.task_id
    WHERE a.user_id=f.user_id AND t.state='completed' AND (a.system_id IS NULL OR a.system_id=f.system_id)),'-infinity'::timestamptz)
   AND NOT EXISTS(SELECT 1 FROM infrastructure_assessed a JOIN tasks t ON t.id=a.task_id WHERE a.task_id=f.task_id AND t.state<>'completed')
 )
 SELECT count(*) INTO different FROM (
  (SELECT id FROM vorher EXCEPT SELECT id FROM nachher) UNION ALL (SELECT id FROM nachher EXCEPT SELECT id FROM vorher)) d;
 -- Jede Prüfung hat eine Angabe, keine Frage hat eine: damit bleibt auch „Zuletzt geprüft“ gleich.
 different:=different+(SELECT count(*) FROM infrastructure_tasks i
  WHERE (i.kind='check') <> EXISTS(SELECT 1 FROM infrastructure_assessed a WHERE a.task_id=i.task_id));
 IF different>0 THEN
  RAISE EXCEPTION 'Migration 433 bricht ab: % Einträge würden anders gelten als vorher. Nichts wurde geändert.', different;
 END IF;
END $$;
ALTER TABLE infrastructure_tasks DROP COLUMN kind;
-- „Jetzt prüfen“ nennt jedes System des Bestands (bisher stand für alle eine leere Liste): keine Grenze von 200.
ALTER TABLE infrastructure_tasks DROP CONSTRAINT infrastructure_tasks_systems_check;
