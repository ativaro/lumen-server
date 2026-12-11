-- Lumen handelt: a change of a mail in the mailbox itself (read, star, move) and a reference filed in a project are
-- steps like a reminder: areas mail and tasks, the same levels, the same way back. Only the allowed kinds grow;
-- no row changes.
ALTER TABLE acts DROP CONSTRAINT acts_kind_check,
 ADD CONSTRAINT acts_kind_check CHECK(kind IN ('note','reminder','task','mail_sort','mail_change','project_link','file','household'));
