ALTER TABLE project_items DROP CONSTRAINT project_items_kind_check;
ALTER TABLE project_items DROP CONSTRAINT project_items_check;
ALTER TABLE project_items ADD CONSTRAINT project_items_kind_check CHECK(kind IN ('project','initiative','manual','research','analysis','automation'));
ALTER TABLE project_items ADD CONSTRAINT project_items_check CHECK(
 (kind='project' AND id=workspace_id AND parent_id IS NULL) OR
 (kind='initiative' AND parent_id=workspace_id AND id!=workspace_id) OR
 (kind IN ('manual','research','analysis','automation') AND parent_id IS NOT NULL AND id!=workspace_id));
ALTER TABLE project_items ADD COLUMN operation text NOT NULL DEFAULT 'analysis' CHECK(operation IN ('analysis','research'));
ALTER TABLE project_items ADD COLUMN interval_minutes integer NOT NULL DEFAULT 1440 CHECK(interval_minutes BETWEEN 60 AND 525600);
ALTER TABLE routines ADD COLUMN project_item_id uuid UNIQUE;
ALTER TABLE routines ADD CONSTRAINT routines_project_item FOREIGN KEY(project_item_id,workspace_id) REFERENCES project_items(id,workspace_id);
ALTER TABLE routines ADD COLUMN project_error text NOT NULL DEFAULT '';
-- Project collaborators can inspect/pause a shared automation; activation binds it to the acting user.
CREATE POLICY project_routines_read ON routines FOR SELECT USING(project_item_id IS NOT NULL AND lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY project_routines_update ON routines FOR UPDATE USING(project_item_id IS NOT NULL AND lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(project_item_id IS NOT NULL AND lumen_role(workspace_id) IN ('manager','editor'));
