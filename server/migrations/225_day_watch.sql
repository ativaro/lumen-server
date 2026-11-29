-- Wachdienst („Lumen bleibt dran“, Schritt 2): a prepared assistant routine that looks every
-- 15 minutes outside the quiet hours of Lumen Notification. A look counts what is new without a
-- model; only then a model run reads with lumen_news_since and decides whether a notice is worth
-- it. `push_budget` bounds how many of its notices a day may push. Additive: existing routines keep
-- their template and columns' meaning.
ALTER TABLE routines DROP CONSTRAINT routines_template_check;
ALTER TABLE routines ADD CONSTRAINT routines_template_check
 CHECK(template IN ('','morning_overview','day_watch'));
ALTER TABLE routines DROP CONSTRAINT routines_template_schedule;
ALTER TABLE routines ADD CONSTRAINT routines_template_schedule
 CHECK(template='' OR kind='assistant' AND (template='morning_overview' AND trigger='schedule'
  OR template='day_watch' AND trigger='interval'));
CREATE UNIQUE INDEX routines_one_day_watch ON routines(user_id) WHERE template='day_watch';
ALTER TABLE routines ADD COLUMN push_budget smallint NOT NULL DEFAULT 8 CHECK(push_budget BETWEEN 0 AND 50);
-- One row per look: since when, how many new items the count found per area, and the model run it
-- started (none when nothing was new, or `held` when quiet budget or a running look stopped it).
CREATE TABLE day_watch_looks (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 routine_id uuid NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
 since timestamptz NOT NULL,
 at timestamptz NOT NULL DEFAULT now(),
 fresh integer NOT NULL CHECK(fresh>=0),
 areas jsonb NOT NULL DEFAULT '{}',
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 held text NOT NULL DEFAULT '' CHECK(held IN ('','budget'))
);
CREATE INDEX day_watch_looks_recent ON day_watch_looks(routine_id,at DESC);
ALTER TABLE day_watch_looks ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_day_watch_looks ON day_watch_looks FOR ALL
 USING(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()))
 WITH CHECK(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON day_watch_looks TO lumen_app;
GRANT USAGE ON SEQUENCE day_watch_looks_id_seq TO lumen_app;
