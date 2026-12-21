-- Every other change of a run she watches waits for her yes after foreign content, as a step of kind `tool` (`acts_tool`):
-- only the check on the kinds is widened; no row changes.
ALTER TABLE acts DROP CONSTRAINT acts_kind_check,
 ADD CONSTRAINT acts_kind_check CHECK(kind IN ('note','reminder','task','mail_sort','mail_change','project_link','project_task','project_update','file','household','quiet','tool'));
