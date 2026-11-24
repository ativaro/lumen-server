-- Infrastructure app: one Notes collection "Infrastruktur" for all systems of an owner. A system
-- has one note there (its title is the system's name); a task is a note of its own with a section
-- per system. `note_id` is the system's note. Additive; a system entered before keeps its old
-- collection name and has no note here: the app shows it as to be entered again, and nothing of
-- its old notes is touched.
ALTER TABLE infrastructure_systems ADD COLUMN note_id uuid;
