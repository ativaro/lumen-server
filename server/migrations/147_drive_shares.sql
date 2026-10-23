CREATE TABLE drive_shares (
 id uuid PRIMARY KEY,
 resource_kind text NOT NULL CHECK(resource_kind IN ('file','folder')),
 resource_id uuid NOT NULL,
 owner_id uuid NOT NULL REFERENCES users(id),
 recipient_id uuid NOT NULL REFERENCES users(id),
 role text NOT NULL DEFAULT 'reader' CHECK(role IN ('reader','editor')),
 created timestamptz NOT NULL DEFAULT now(),
 CHECK(owner_id<>recipient_id),
 UNIQUE(resource_kind,resource_id,recipient_id)
);
CREATE INDEX drive_shares_recipient ON drive_shares(recipient_id,resource_kind,resource_id);
CREATE INDEX drive_shared_folder_files ON files(folder_id,workspace_id) WHERE purpose='user';

CREATE FUNCTION lumen_drive_can_share(kind text, resource uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN kind='file' THEN EXISTS(
  SELECT 1 FROM files f JOIN workspaces w ON w.id=f.workspace_id
  WHERE f.family=resource AND f.current AND f.purpose='user' AND NOT f.trashed AND w.owner_id=lumen_uid())
 ELSE kind='folder' AND EXISTS(
  SELECT 1 FROM file_folders f JOIN workspaces w ON w.id=f.workspace_id
  WHERE f.id=resource AND NOT f.trashed AND w.owner_id=lumen_uid()) END
$$;

ALTER TABLE drive_shares ENABLE ROW LEVEL SECURITY;
CREATE POLICY share_read ON drive_shares FOR SELECT USING(owner_id=lumen_uid() OR recipient_id=lumen_uid());
CREATE POLICY share_write ON drive_shares FOR ALL USING(owner_id=lumen_uid())
 WITH CHECK(owner_id=lumen_uid() AND lumen_drive_can_share(resource_kind,resource_id));
GRANT SELECT,INSERT,UPDATE,DELETE ON drive_shares TO lumen_app;

CREATE FUNCTION lumen_drive_shared_folders(writable boolean DEFAULT false) RETURNS TABLE(id uuid,workspace_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH RECURSIVE tree AS (
  SELECT f.id,f.workspace_id,ARRAY[f.id] AS path FROM drive_shares s
  JOIN file_folders f ON s.resource_kind='folder' AND f.id=s.resource_id
  JOIN workspaces w ON w.id=f.workspace_id AND w.owner_id=s.owner_id
  WHERE s.recipient_id=lumen_uid() AND (NOT writable OR s.role='editor') AND (writable OR NOT f.trashed)
  UNION ALL
  SELECT f.id,f.workspace_id,t.path||f.id FROM file_folders f
  JOIN tree t ON f.parent_id=t.id AND f.workspace_id=t.workspace_id
  WHERE (writable OR NOT f.trashed) AND cardinality(t.path)<32 AND NOT f.id=ANY(t.path)
 ) SELECT DISTINCT t.id,t.workspace_id FROM tree t
$$;

CREATE FUNCTION lumen_drive_shared_families(writable boolean DEFAULT false) RETURNS TABLE(family uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH incoming AS MATERIALIZED (SELECT * FROM drive_shares WHERE recipient_id=lumen_uid() AND (NOT writable OR role='editor')),
 folders AS MATERIALIZED (SELECT * FROM lumen_drive_shared_folders(writable))
 SELECT f.family FROM incoming s JOIN files f ON s.resource_kind='file' AND s.resource_id=f.family
 JOIN workspaces w ON w.id=f.workspace_id AND w.owner_id=s.owner_id
 WHERE (writable OR f.current) AND f.purpose='user' AND (writable OR NOT f.trashed)
 UNION
 SELECT f.family FROM folders d JOIN files f ON f.folder_id=d.id AND f.workspace_id=d.workspace_id
 WHERE (writable OR f.current) AND f.purpose='user' AND (writable OR NOT f.trashed)
$$;

REVOKE ALL ON FUNCTION lumen_drive_can_share(text,uuid),lumen_drive_shared_folders(boolean),lumen_drive_shared_families(boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_can_share(text,uuid),lumen_drive_shared_folders(boolean),lumen_drive_shared_families(boolean) TO lumen_app;

CREATE POLICY drive_shared_files ON files FOR SELECT
 USING(purpose='user' AND (family IN(SELECT s.family FROM lumen_drive_shared_families() s) OR family IN(SELECT s.family FROM lumen_drive_shared_families(true) s) OR folder_id IN(SELECT s.id FROM lumen_drive_shared_folders(true) s)));
CREATE POLICY drive_shared_folders ON file_folders FOR SELECT
 USING((NOT trashed AND id IN(SELECT s.id FROM lumen_drive_shared_folders() s)) OR id IN(SELECT s.id FROM lumen_drive_shared_folders(true) s) OR parent_id IN(SELECT s.id FROM lumen_drive_shared_folders(true) s));
CREATE POLICY drive_shared_favorites ON file_favorites FOR ALL
 USING(user_id=lumen_uid() AND EXISTS(SELECT 1 FROM files f WHERE f.family=file_favorites.family AND f.workspace_id=file_favorites.workspace_id AND f.purpose='user' AND f.current))
 WITH CHECK(user_id=lumen_uid() AND EXISTS(SELECT 1 FROM files f WHERE f.family=file_favorites.family AND f.workspace_id=file_favorites.workspace_id AND f.purpose='user' AND f.current));
CREATE POLICY drive_shared_events ON events FOR SELECT USING(
 (kind LIKE 'file.%' AND EXISTS(SELECT 1 FROM files f WHERE f.family IN(SELECT s.family FROM lumen_drive_shared_families() s)
  AND f.workspace_id=events.workspace_id AND (f.id::text=events.payload->>'id' OR f.family::text=events.payload->>'family')))
 OR (kind LIKE 'folder.%' AND EXISTS(SELECT 1 FROM lumen_drive_shared_folders() f WHERE f.workspace_id=events.workspace_id AND f.id::text=events.payload->>'id'))
);

CREATE FUNCTION lumen_drive_file_write(scope uuid, resource uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT coalesce(lumen_role(scope) IN ('manager','editor'),false) OR EXISTS(
 SELECT 1 FROM files f WHERE f.workspace_id=scope AND f.family=resource AND f.purpose='user'
 AND f.family IN(SELECT s.family FROM lumen_drive_shared_families(true) s))
$$;
CREATE FUNCTION lumen_drive_folder_write(scope uuid, resource uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT coalesce(lumen_role(scope) IN ('manager','editor'),false) OR EXISTS(
 SELECT 1 FROM lumen_drive_shared_folders(true) f WHERE f.workspace_id=scope AND f.id=resource)
$$;
REVOKE ALL ON FUNCTION lumen_drive_file_write(uuid,uuid),lumen_drive_folder_write(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_file_write(uuid,uuid),lumen_drive_folder_write(uuid,uuid) TO lumen_app;
CREATE POLICY drive_edit_files ON files FOR UPDATE
 USING(purpose='user' AND lumen_drive_file_write(workspace_id,family))
 WITH CHECK(purpose='user' AND (lumen_drive_file_write(workspace_id,family) OR lumen_drive_folder_write(workspace_id,folder_id)));
CREATE POLICY drive_add_files ON files FOR INSERT
 WITH CHECK(purpose='user' AND author_id=lumen_uid() AND (lumen_drive_file_write(workspace_id,family) OR lumen_drive_folder_write(workspace_id,folder_id)));
CREATE POLICY drive_edit_folders ON file_folders FOR UPDATE
 USING(lumen_drive_folder_write(workspace_id,id)) WITH CHECK(lumen_drive_folder_write(workspace_id,id));
CREATE POLICY drive_add_folders ON file_folders FOR INSERT WITH CHECK(lumen_drive_folder_write(workspace_id,parent_id));
CREATE POLICY drive_edit_events ON events FOR INSERT WITH CHECK(
 (kind IN ('file.created','file.updated','file.trashed','file.restored') AND EXISTS(
 SELECT 1 FROM files f WHERE f.workspace_id=events.workspace_id AND (f.id::text=events.payload->>'id' OR f.family::text=events.payload->>'family') AND f.purpose='user' AND lumen_drive_file_write(f.workspace_id,f.family)))
 OR (kind IN ('folder.created','folder.changed') AND EXISTS(
 SELECT 1 FROM file_folders f WHERE f.workspace_id=events.workspace_id AND f.id::text=events.payload->>'id' AND lumen_drive_folder_write(f.workspace_id,f.id)))
);
