ALTER TABLE project_items ADD COLUMN code_entry_id uuid REFERENCES code_library(id);
ALTER TABLE project_items ADD COLUMN code_revision integer CHECK(code_revision>0);
ALTER TABLE project_items ADD CONSTRAINT project_task_code_binding CHECK(
 (code_entry_id IS NULL AND code_revision IS NULL) OR (kind='manual' AND code_entry_id IS NOT NULL AND code_revision IS NOT NULL));

CREATE TABLE project_task_actions (
 item_id uuid NOT NULL,
 project_id uuid NOT NULL,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 entry_id uuid NOT NULL REFERENCES code_library(id),
 kind text NOT NULL CHECK(kind IN ('flow','task')),
 run_id uuid NOT NULL,
 PRIMARY KEY(item_id,user_id),
 FOREIGN KEY(item_id,project_id) REFERENCES project_items(id,project_id) ON DELETE CASCADE
);
ALTER TABLE project_task_actions ENABLE ROW LEVEL SECURITY;
CREATE POLICY project_task_actions_own ON project_task_actions USING(
 user_id=lumen_uid() AND lumen_collection_role(project_id) IS NOT NULL)
 WITH CHECK(user_id=lumen_uid() AND lumen_collection_role(project_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON project_task_actions TO lumen_app;

CREATE TABLE project_task_reminders (
 item_id uuid NOT NULL,
 project_id uuid NOT NULL,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 due timestamptz NOT NULL,
 phone boolean NOT NULL DEFAULT false,
 notification_id bigint NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
 PRIMARY KEY(item_id,user_id),
 FOREIGN KEY(item_id,project_id) REFERENCES project_items(id,project_id) ON DELETE CASCADE
);
ALTER TABLE project_task_reminders ENABLE ROW LEVEL SECURITY;
CREATE POLICY project_task_reminders_own ON project_task_reminders USING(
 user_id=lumen_uid() AND lumen_collection_role(project_id) IS NOT NULL)
 WITH CHECK(user_id=lumen_uid() AND lumen_collection_role(project_id) IS NOT NULL);
GRANT SELECT,INSERT,UPDATE,DELETE ON project_task_reminders TO lumen_app;

CREATE FUNCTION lumen_project_task_reminder_current(notice bigint) RETURNS boolean
 LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM project_task_reminders r JOIN project_items i ON i.id=r.item_id
 JOIN project_collections p ON p.id=r.project_id WHERE r.notification_id=notice
 AND r.user_id=lumen_uid() AND lumen_collection_role(p.id) IS NOT NULL
 AND i.kind='manual' AND NOT i.done AND NOT i.archived AND NOT p.archived)
$$;
REVOKE ALL ON FUNCTION lumen_project_task_reminder_current(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_project_task_reminder_current(bigint) TO lumen_app;

CREATE FUNCTION project_task_reminder_changed() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF NEW.kind='manual' THEN
  UPDATE notifications n SET title=CASE WHEN u.active AND (p.owner_id=r.user_id OR m.role IS NOT NULL) THEN NEW.title ELSE n.title END,
   resolved=CASE WHEN NEW.done OR NEW.archived OR NOT u.active OR (p.owner_id!=r.user_id AND m.role IS NULL) THEN true ELSE n.resolved END,
   push_pending=CASE WHEN NEW.done OR NEW.archived OR NOT u.active OR (p.owner_id!=r.user_id AND m.role IS NULL) THEN false ELSE n.push_pending END,
   updated=clock_timestamp()
  FROM project_task_reminders r JOIN project_collections p ON p.id=r.project_id
  JOIN users u ON u.id=r.user_id LEFT JOIN project_collection_members m ON m.project_id=p.id AND m.user_id=r.user_id
  WHERE r.item_id=NEW.id AND n.id=r.notification_id;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION project_task_reminder_changed() FROM PUBLIC;
CREATE TRIGGER project_task_reminder_changed AFTER UPDATE OF title,done,archived ON project_items
 FOR EACH ROW EXECUTE FUNCTION project_task_reminder_changed();
