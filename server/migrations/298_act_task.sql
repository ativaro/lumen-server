-- Lumen handelt: „eine Aufgabe anlegen“ is a step like a reminder (area tasks, the same levels, the same way back).
ALTER TABLE acts DROP CONSTRAINT acts_kind_check,
 ADD CONSTRAINT acts_kind_check CHECK(kind IN ('note','reminder','task','mail_sort','file','household'));
