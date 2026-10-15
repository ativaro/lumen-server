-- Projects collect references; creating one must never create a data workspace.
CREATE TABLE project_collections (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 title text NOT NULL CHECK(length(btrim(title)) BETWEEN 1 AND 160),
 notes text NOT NULL DEFAULT '',
 archived boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1,
 legacy_scope uuid UNIQUE REFERENCES workspaces(id),
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE project_collection_members (
 project_id uuid NOT NULL REFERENCES project_collections(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id),
 role text NOT NULL CHECK(role IN ('manager','editor','reader')),
 PRIMARY KEY(project_id,user_id)
);
CREATE FUNCTION lumen_collection_role(p uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN c.legacy_scope IS NOT NULL THEN lumen_role(c.legacy_scope)
             WHEN c.owner_id=lumen_uid() THEN 'manager' ELSE m.role END
 FROM project_collections c
 LEFT JOIN project_collection_members m ON m.project_id=c.id AND m.user_id=lumen_uid()
 JOIN users u ON u.id=lumen_uid() AND u.active WHERE c.id=p
$$;
REVOKE ALL ON FUNCTION lumen_collection_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_collection_role(uuid) TO lumen_app;
CREATE TABLE project_collection_links (
 project_id uuid NOT NULL REFERENCES project_collections(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK(kind IN ('file','note','conversation','task','project_task')),
 resource_id uuid NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id,kind,resource_id)
);
ALTER TABLE project_collections ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_collection_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_collection_links ENABLE ROW LEVEL SECURITY;
CREATE POLICY collection_read ON project_collections FOR SELECT USING(owner_id=lumen_uid() OR lumen_collection_role(id) IS NOT NULL);
CREATE POLICY collection_insert ON project_collections FOR INSERT WITH CHECK(owner_id=lumen_uid() AND legacy_scope IS NULL);
CREATE POLICY collection_update ON project_collections FOR UPDATE USING(lumen_collection_role(id) IN ('manager','editor')) WITH CHECK(lumen_collection_role(id) IN ('manager','editor'));
CREATE POLICY collection_member_read ON project_collection_members FOR SELECT USING(lumen_collection_role(project_id) IS NOT NULL);
CREATE POLICY collection_member_write ON project_collection_members FOR ALL USING(lumen_collection_role(project_id)='manager') WITH CHECK(lumen_collection_role(project_id)='manager');
CREATE POLICY collection_link_read ON project_collection_links FOR SELECT USING(lumen_collection_role(project_id) IS NOT NULL);
CREATE POLICY collection_link_write ON project_collection_links FOR ALL USING(lumen_collection_role(project_id) IN ('manager','editor')) WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON project_collections TO lumen_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON project_collection_members,project_collection_links TO lumen_app;

-- Preserve old project IDs, memberships and original objects. Private inboxes
-- without an actual project root must not turn into projects automatically.
INSERT INTO project_collections(id,owner_id,title,notes,archived,revision,legacy_scope,created,updated)
 SELECT w.id,w.owner_id,coalesce(p.title,w.title),coalesce(p.notes,''),coalesce(p.archived,false),
        greatest(coalesce(p.revision,1),1),w.id,w.created,coalesce(p.updated,w.created)
 FROM workspaces w LEFT JOIN project_items p ON p.id=w.id AND p.kind='project'
 WHERE NOT w.private OR p.id IS NOT NULL;
INSERT INTO project_collection_members SELECT m.workspace_id,m.user_id,m.role
 FROM memberships m JOIN project_collections c ON c.id=m.workspace_id;
INSERT INTO project_collection_links(project_id,kind,resource_id)
 SELECT c.id,'file',f.id FROM project_collections c JOIN files f ON f.workspace_id=c.legacy_scope
 WHERE f.purpose='user' AND f.current AND NOT f.trashed
 UNION SELECT c.id,'note',d.id FROM project_collections c JOIN documents d ON d.workspace_id=c.legacy_scope
 WHERE d.kind='note' AND NOT d.deleted
 UNION SELECT c.id,'conversation',t.conversation_id FROM project_collections c JOIN tasks t ON t.workspace_id=c.legacy_scope
 WHERE t.kind='assistant' AND t.conversation_id IS NOT NULL AND NOT t.dismissed
 UNION SELECT c.id,'task',t.id FROM project_collections c JOIN tasks t ON t.workspace_id=c.legacy_scope
 WHERE t.kind!='assistant' AND NOT t.dismissed
 UNION SELECT c.id,'project_task',p.id FROM project_collections c JOIN project_items p ON p.workspace_id=c.legacy_scope
 WHERE p.kind!='project';
