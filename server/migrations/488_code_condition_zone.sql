-- The zone of the person who saved a flow: its conditions read hour and weekday there. A column of its own, as
-- the version before refuses a key it does not know in the stored flow. NULL: saved before, it keeps its zones.
ALTER TABLE code_library ADD COLUMN condition_zone text;
