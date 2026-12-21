-- The names a step pointed at while she decided it (or it ran without asking): the history of steps says them as they were
-- then, not as the project or the file is called today. A step of before has none stored and shows the names of today; no row changes.
ALTER TABLE acts ADD COLUMN names jsonb CHECK(names IS NULL OR jsonb_typeof(names)='object');
