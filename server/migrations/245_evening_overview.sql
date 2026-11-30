-- Abendüberblick: the counterpart of the Morgenüberblick, the same prepared routine at a chosen
-- time before the quiet time, read with lumen_news_since under the skill lumen-overview. One per
-- person. Additive: no row changes; the checks keep every value so far and admit the new one.
ALTER TABLE routines DROP CONSTRAINT routines_template_check;
ALTER TABLE routines ADD CONSTRAINT routines_template_check
 CHECK(template IN ('','morning_overview','evening_overview','day_watch','initiative'));
ALTER TABLE routines DROP CONSTRAINT routines_template_schedule;
ALTER TABLE routines ADD CONSTRAINT routines_template_schedule
 CHECK(template='' OR kind='assistant' AND (template IN ('morning_overview','evening_overview') AND trigger='schedule'
  OR template='day_watch' AND trigger='interval' OR template='initiative' AND project_item_id IS NOT NULL));
CREATE UNIQUE INDEX routines_one_evening_overview ON routines(user_id) WHERE template='evening_overview';
