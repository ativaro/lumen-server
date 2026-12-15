-- Das KI-Budget zählt die verbrauchte Textmenge (Token) der automatischen Läufe, nicht ihre Starts. Die Wahl einer Person
-- steht in der neuen Spalte `daily_tokens`; ohne Wert gilt die Voreinstellung des Servers (`automation_policy::budget`).
-- Nur eine neue Spalte ohne Wert und eine Vorgabe für die alte: keine Zeile wird umgeschrieben, verschoben oder gelöscht.
-- `daily_limit` (Läufe am Tag) wird nicht mehr gelesen. Ob ein dort gespeicherter Wert in Token umgerechnet oder verworfen
-- wird, ist eine Entscheidung des Nutzers; bis dahin bleibt die Spalte unberührt. Die Vorgabe 96 (die bisherige
-- Voreinstellung) hält die Zeile einer Person, die nach dieser Änderung ihr Budget in Token speichert, für das frühere
-- Programm lesbar, falls der Stand zurückgenommen wird.
ALTER TABLE automatic_model_preferences ADD COLUMN daily_tokens bigint CHECK(daily_tokens BETWEEN 1 AND 1000000000000);
ALTER TABLE automatic_model_preferences ALTER COLUMN daily_limit SET DEFAULT 96;
