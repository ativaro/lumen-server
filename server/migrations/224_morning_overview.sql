-- Morgenüberblick: an assistant routine at a chosen time that reads what is new with
-- lumen_news_since and sends one short notice. `template` names the prepared routine it came from;
-- the run reads its rule from the skill lumen-morning-overview. One per person. Additive: existing
-- routines keep template '' and behave as before.
ALTER TABLE routines
 ADD COLUMN template text NOT NULL DEFAULT '' CHECK(template IN ('','morning_overview'));
ALTER TABLE routines ADD CONSTRAINT routines_template_schedule
 CHECK(template='' OR (kind='assistant' AND trigger='schedule'));
CREATE UNIQUE INDEX routines_one_morning_overview ON routines(user_id) WHERE template='morning_overview';
