-- `push_mode` sagt, wie ein Hinweis zum Handy geht. Bei „nur Posteingang“ geht er gar nicht zum Handy (`push_pending` ist
-- false), wurde aber als „immediate“ gespeichert. Ab jetzt steht dort „inbox“ (`notification_delivery::Mode::stored`, die eine
-- Stelle, die es schreibt). Die Einschränkung wird nur erweitert: Jede vorhandene Zeile erfüllt sie weiter, keine Zeile wird
-- umgeschrieben, und die Prüfung der vorhandenen Zeilen unter Sperre entfällt (NOT VALID); sie gilt für neue und geänderte.
ALTER TABLE notifications DROP CONSTRAINT notifications_push_mode_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_push_mode_check CHECK(push_mode IN ('inbox','immediate','digest')) NOT VALID;
