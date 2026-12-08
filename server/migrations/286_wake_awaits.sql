-- Wecken auf „Rechner wieder da“ und „Befehl fertig“: worauf ein Wecken wartet. Nur eine Zugabe, keine
-- Zeile wird umgeschrieben. NULL für jedes andere Wecken und jede Routine.
--  awaits  {"computer": Gerätekennung oder "" (Lumens Rechner), "name": Name des Geräts, "command":
--          Kennung des erwarteten Befehls oder "" (nur der Rechner), "since": wann es gesetzt wurde}
ALTER TABLE routines ADD COLUMN awaits jsonb;
