-- Selbst-Wecken (Entscheidung vom 01.12.2026): Ein Lauf setzt sich selbst einen späteren Start.
-- Ein Wecken ist eine Zeile in routines mit der Herkunft „lumen“ und dem Gespräch, in dem es gesetzt
-- wurde; es gibt keine eigene Tabelle und keine eigene Lauf-Art. Die Migration ergänzt nur Spalten
-- und schreibt keine Zeile um: jede vorhandene Routine bleibt „von der Person“.
--  origin             'person' (eingerichtet von der Person) oder 'lumen' (von Lumen gesetzt)
--  wake_conversation  das Gespräch, das der geweckte Lauf fortsetzt (nur bei 'lumen')
--  once               ein einmaliges Wecken: nach seinem Start ist es beendet
--  until              Enddatum: danach beendet sich das Wecken von selbst
--  chain              die Kette automatischer Läufe, aus der es gesetzt wurde (Kettenregel)
--  ended              beendet (von der Person, von Lumen, durch Enddatum oder durch den einmaligen Start);
--                     die Zeile bleibt zwei Tage, damit die Läufe im KI-Budget der 24 Stunden zählen
--  after_foreign      gesetzt (oder im Auftrag geändert), nachdem der Lauf fremden Inhalt gelesen hatte
--  edited             der Auftrag wurde nach dem Setzen von Lumen geändert (wann)
--  resumed            die Person hat ein angehaltenes Wecken weiterlaufen lassen: Leerläufe zählen ab da
--  pending            externe Ereignisse, die in der Ruhezeit ankamen und danach einen Lauf starten
--  consumed           Schlüssel der Ereignisse, die schon einen Lauf gestartet haben (sie starten keinen zweiten)
ALTER TABLE routines
 ADD COLUMN origin text NOT NULL DEFAULT 'person',
 ADD COLUMN wake_conversation uuid,
 ADD COLUMN once boolean NOT NULL DEFAULT false,
 ADD COLUMN until timestamptz,
 ADD COLUMN chain jsonb NOT NULL DEFAULT '[]'::jsonb,
 ADD COLUMN ended timestamptz,
 ADD COLUMN after_foreign boolean NOT NULL DEFAULT false,
 ADD COLUMN edited timestamptz,
 ADD COLUMN resumed timestamptz,
 ADD COLUMN pending jsonb NOT NULL DEFAULT '[]'::jsonb,
 ADD COLUMN consumed jsonb NOT NULL DEFAULT '[]'::jsonb,
 ADD CONSTRAINT routines_origin_check CHECK(origin IN ('person','lumen')),
 ADD CONSTRAINT routines_wake_check CHECK(
  (origin='lumen' AND wake_conversation IS NOT NULL AND project_item_id IS NULL)
  OR (origin='person' AND wake_conversation IS NULL AND NOT once AND until IS NULL AND ended IS NULL
      AND chain='[]'::jsonb AND NOT after_foreign AND edited IS NULL AND resumed IS NULL AND pending='[]'::jsonb
      AND consumed='[]'::jsonb));
CREATE INDEX routines_wake_active ON routines(user_id) WHERE origin='lumen' AND ended IS NULL;
CREATE INDEX routines_wake_ended ON routines(ended) WHERE ended IS NOT NULL;
-- Ein wartendes Ereignis wird mit dem Start seines Laufs verknüpft (outcome 'later' wird 'started').
GRANT UPDATE(outcome,task_id) ON routine_events TO lumen_app;
