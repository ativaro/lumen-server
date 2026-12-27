-- Infrastructure app: a task on a rhythm is an ordinary routine, so the app's own table of schedules goes. Nothing is
-- converted: the migration stops while a schedule exists, and the person removes it in the old state first.
LOCK TABLE infrastructure_schedules IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE found bigint;
BEGIN
 SELECT count(*) INTO found FROM infrastructure_schedules;
 IF found>0 THEN
  RAISE EXCEPTION 'Migration (Zeitpläne werden Routinen) bricht ab: Es gibt noch % Zeitpläne in der Infrastruktur. Nichts wurde geändert. Im bisherigen Stand unter Infrastruktur bei jeder Aufgabe den Rhythmus entfernen, dann aktualisieren und die Zeitpläne unter Routinen neu anlegen. Geht das nicht (Konto deaktiviert, Aufgabe gelöscht), löscht dieser Befehl auf dem Server alle Zeitpläne aller Konten und sonst nichts: docker exec lumen-server-db-1 psql -U lumen -d lumen -c ''DELETE FROM infrastructure_schedules'' (bei anderem Instanznamen <Name>-db-1; mit Kubernetes: kubectl -n <Namespace> exec statefulset/<Name>-db -- psql -U lumen -d lumen -c ''DELETE FROM infrastructure_schedules'').', found
   -- The sentence of the updates page: `Reason` in rust/src/update_window.rs.
   USING HINT = '{"de":"In der Infrastruktur steht noch ein Rhythmus an einer Aufgabe. Nimm ihn dort weg und versuche es noch einmal. Ist dort keiner zu sehen, muss nachsehen, wer deinen Server betreut.","en":"A task in Infrastructure still has a schedule. Remove it there and try again. If there is none to be seen, whoever looks after your server needs to check."}';
 END IF;
END $$;
DROP TABLE infrastructure_schedules;
