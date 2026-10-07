CREATE TABLE project_items (
 id uuid PRIMARY KEY,
 workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 parent_id uuid,
 kind text NOT NULL CHECK(kind IN ('project','initiative','manual','research','analysis')),
 title text NOT NULL CHECK(length(btrim(title)) BETWEEN 1 AND 160),
 notes text NOT NULL DEFAULT '',
 goal text NOT NULL DEFAULT '',
 attachments jsonb NOT NULL DEFAULT '[]',
 depends uuid[] NOT NULL DEFAULT '{}',
 done boolean NOT NULL DEFAULT false,
 archived boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,workspace_id),
 FOREIGN KEY(parent_id,workspace_id) REFERENCES project_items(id,workspace_id),
 CHECK((kind='project' AND id=workspace_id AND parent_id IS NULL) OR
       (kind='initiative' AND parent_id=workspace_id AND id!=workspace_id) OR
       (kind IN ('manual','research','analysis') AND parent_id IS NOT NULL AND id!=workspace_id))
);
CREATE INDEX project_items_workspace ON project_items(workspace_id,created);
CREATE TABLE project_runs (
 task_id uuid PRIMARY KEY REFERENCES tasks(id),
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 item_id uuid NOT NULL,
 request_id uuid NOT NULL,
 snapshot jsonb NOT NULL,
 UNIQUE(workspace_id,request_id),
 FOREIGN KEY(item_id,workspace_id) REFERENCES project_items(id,workspace_id)
);
CREATE INDEX project_runs_item ON project_runs(item_id);
ALTER TABLE project_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY project_items_read ON project_items FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY project_items_insert ON project_items FOR INSERT WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY project_items_update ON project_items FOR UPDATE USING(lumen_role(workspace_id) IN ('manager','editor')) WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY project_runs_read ON project_runs FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY project_runs_insert ON project_runs FOR INSERT WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON project_items TO lumen_app;
GRANT SELECT,INSERT ON project_runs TO lumen_app;
