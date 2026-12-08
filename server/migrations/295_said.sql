-- Dazwischenreden: was die Person in einen Lauf schreibt, während er arbeitet. Es liegt am Lauf selbst. Nur eine
-- Zugabe, keine Zeile wird umgeschrieben.
--  said  [{"key": Wiederholschlüssel, "text", "at", "message": Nachricht in der Engine-Sitzung, "read": true}]
ALTER TABLE tasks ADD COLUMN said jsonb NOT NULL DEFAULT '[]';
