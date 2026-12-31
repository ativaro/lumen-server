-- A preference can only subtract from Drive's grants. It grants no access itself.
CREATE TABLE photo_hidden_folders (
 user_id uuid REFERENCES users(id) ON DELETE CASCADE,
 folder_id uuid REFERENCES file_folders(id) ON DELETE CASCADE,
 PRIMARY KEY(user_id,folder_id)
);
ALTER TABLE photo_hidden_folders ENABLE ROW LEVEL SECURITY;
CREATE POLICY mine ON photo_hidden_folders USING(user_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON photo_hidden_folders TO lumen_app;

-- Only the intersection may leave this function. Library roots above the grant stay private.
CREATE FUNCTION lumen_photo_shares()
RETURNS TABLE(folder_id uuid, root_id uuid, name text, shared_by text, visible boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH RECURSIVE grants AS MATERIALIZED (
   SELECT s.resource_id root,s.owner_id,u.name person,r.name title,h.folder_id IS NULL shown
   FROM drive_shares s JOIN users u ON u.id=s.owner_id AND u.active
   JOIN file_folders r ON r.id=s.resource_id AND r.owner_user_id=u.id AND NOT r.trashed
   LEFT JOIN photo_hidden_folders h ON h.user_id=s.recipient_id AND h.folder_id=s.resource_id
   WHERE s.resource_kind='folder' AND s.recipient_id=lumen_uid()
   AND EXISTS(SELECT FROM users WHERE id=lumen_uid() AND active)
 ), paths AS (
   SELECT root id,root,1 depth FROM grants
   UNION ALL SELECT f.id,p.root,p.depth+1 FROM paths p JOIN file_folders f ON f.parent_id=p.id
    WHERE NOT f.trashed AND p.depth<32
 ), library AS (
   SELECT d.id,d.data_owner,1 depth FROM photo_libraries l JOIN file_folders d ON d.id=l.folder_id
   WHERE l.enabled AND NOT d.trashed AND l.owner_user_id IN(SELECT owner_id FROM grants)
   AND l.owner_project_id IS NULL
   UNION ALL SELECT d.id,d.data_owner,l.depth+1 FROM library l JOIN file_folders d ON d.parent_id=l.id
   WHERE NOT d.trashed AND d.data_owner=l.data_owner AND l.depth<32
 )
 SELECT p.id,g.root,g.title,g.person,g.shown FROM paths p JOIN grants g USING(root)
 JOIN library l ON l.id=p.id AND (l.data_owner).user_id=g.owner_id
 JOIN lumen_drive_shared_folders(false) s ON s.id=p.id AND s.data_owner=l.data_owner
$$;
REVOKE ALL ON FUNCTION lumen_photo_shares() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_photo_shares() TO lumen_app;

-- The catalog keeps Drive RLS. Each membership set is hashed once per query.
CREATE VIEW lumen_visible_photos WITH (security_invoker=true) AS
 SELECT f.*,coalesce(f.taken,f.created AT TIME ZONE 'UTC') display_time FROM files f
 WHERE f.current AND f.purpose='user' AND CASE
   WHEN f.folder_id IN (SELECT lumen_photo_folders()) THEN true
   ELSE NOT f.trashed AND f.folder_id IN (SELECT folder_id FROM lumen_photo_shares() WHERE visible) END;
GRANT SELECT ON lumen_visible_photos TO lumen_app;

-- Avoid enumerating all families for the common current folder-grant case.
-- Implied by lumen_drive_shared_families(false) and files_folder_owner. Retain every fallback.
ALTER POLICY drive_shared_files ON files USING (purpose='user' AND (
  (current AND NOT trashed AND folder_id IN (SELECT id FROM lumen_drive_shared_folders(false)))
  OR family IN (SELECT family FROM lumen_drive_shared_families())
  OR family IN (SELECT family FROM lumen_drive_shared_families(true))
  OR folder_id IN (SELECT id FROM lumen_drive_shared_folders(true))));

-- Only published fields of the selected originals may cross the owner boundary.
CREATE VIEW lumen_photo_data WITH (security_barrier=true) AS
 SELECT f.id file_id,f.data_owner,p.width,p.height,p.processed_at,p.thumbnail_id,p.preview_id,p.cell,
   CASE WHEN pg_input_is_valid(p.metadata->>'playback_id','uuid') THEN (p.metadata->>'playback_id')::uuid END playback_id,
   CASE WHEN f.owner_project_id IS NOT NULL OR f.owner_user_id=lumen_uid() THEN p.metadata
     ELSE jsonb_strip_nulls(jsonb_build_object('captured_local',f.taken,'captured_source',p.metadata->'captured_source',
       'latitude',p.metadata->'latitude','longitude',p.metadata->'longitude')) END metadata
 FROM lumen_visible_photos f JOIN photos p ON p.file_id=f.id
 -- The view's CASE cannot use an index: without this each read looks at every file of the server.
 WHERE f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders() UNION ALL SELECT folder_id FROM lumen_photo_shares() WHERE visible));
GRANT SELECT ON lumen_photo_data TO lumen_app;

-- A published variant must still belong to the current, visible original. Never look it up by a caller's variant ID.
-- ROWS: at most one row per asked photo. With the default of 1000 the caller's join reads all of files.
CREATE FUNCTION lumen_photo_media(ids uuid[], kind text) RETURNS SETOF files
LANGUAGE sql STABLE SECURITY DEFINER ROWS 1 SET search_path=public,pg_temp AS $$
 SELECT v.* FROM lumen_photo_data p JOIN files v ON v.id=CASE kind
    WHEN 'thumbnail' THEN p.thumbnail_id WHEN 'preview' THEN p.preview_id WHEN 'playback' THEN p.playback_id END
 WHERE p.file_id=ANY(ids) AND v.purpose='photo_preview' AND v.saved_from=p.file_id
 AND v.data_owner=p.data_owner
$$;
REVOKE ALL ON FUNCTION lumen_photo_media(uuid[],text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_photo_media(uuid[],text) TO lumen_app;
CREATE INDEX files_folder_taken ON files(folder_id,(coalesce(taken,created AT TIME ZONE 'UTC')) DESC,id DESC) WHERE current AND NOT trashed AND purpose='user';

-- The revoked reader cannot see the owner's file event. Invalidate in the reader's
-- own stream, at commit, without disclosing an ID, a path or any other file details.
CREATE FUNCTION lumen_photo_refresh() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE owner_id_ uuid; dirs uuid[]; recipient uuid;
BEGIN
 IF TG_TABLE_NAME='drive_shares' THEN
   IF coalesce(NEW.resource_kind,OLD.resource_kind)<>'folder' THEN RETURN NULL; END IF;
   recipient:=coalesce(NEW.recipient_id,OLD.recipient_id);
 ELSIF TG_TABLE_NAME='users' THEN
   owner_id_:=NEW.id;
 ELSIF TG_TABLE_NAME='files' THEN
   owner_id_:=OLD.owner_user_id;
   dirs:=ARRAY[OLD.folder_id,NEW.folder_id];
 ELSIF TG_TABLE_NAME='photos' THEN
   owner_id_:=NEW.owner_user_id;
   SELECT ARRAY[folder_id] INTO dirs FROM files WHERE id=NEW.file_id;
 ELSE
   owner_id_:=coalesce(NEW.owner_user_id,OLD.owner_user_id);
 END IF;
 IF recipient IS NOT NULL THEN
   INSERT INTO events(data_owner,kind,payload) VALUES(ROW(recipient,NULL)::lumen_data_owner,'photos.settings','{}');
 ELSIF EXISTS(SELECT FROM drive_shares WHERE owner_id=owner_id_ AND resource_kind='folder') THEN
   WITH RECURSIVE parents AS (
     SELECT id,parent_id FROM file_folders WHERE id=ANY(dirs)
     UNION SELECT d.id,d.parent_id FROM parents p JOIN file_folders d ON d.id=p.parent_id
   )
   INSERT INTO events(data_owner,kind,payload)
    SELECT ROW(s.recipient_id,NULL)::lumen_data_owner,
           CASE WHEN TG_TABLE_NAME='photos' THEN 'photos.changed' ELSE 'photos.settings' END,'{}'
    FROM drive_shares s WHERE s.owner_id=owner_id_ AND s.resource_kind='folder'
      AND (dirs IS NULL OR s.resource_id IN (SELECT id FROM parents))
    GROUP BY s.recipient_id;
 END IF;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION lumen_photo_refresh() FROM PUBLIC;
CREATE TRIGGER photo_grant AFTER INSERT OR UPDATE OR DELETE ON drive_shares
 FOR EACH ROW EXECUTE FUNCTION lumen_photo_refresh();
CREATE TRIGGER photo_library_scope AFTER INSERT OR UPDATE OF folder_id,enabled OR DELETE ON photo_libraries
 FOR EACH ROW EXECUTE FUNCTION lumen_photo_refresh();
CREATE TRIGGER photo_folder_scope AFTER UPDATE OF parent_id,trashed ON file_folders
 FOR EACH ROW WHEN (OLD.parent_id IS DISTINCT FROM NEW.parent_id OR OLD.trashed<>NEW.trashed)
 EXECUTE FUNCTION lumen_photo_refresh();
CREATE TRIGGER photo_file_scope AFTER UPDATE OF folder_id,trashed,current ON files
 FOR EACH ROW WHEN (OLD.purpose='user' AND OLD.owner_project_id IS NULL AND
   (OLD.folder_id IS DISTINCT FROM NEW.folder_id OR OLD.trashed<>NEW.trashed OR OLD.current<>NEW.current))
 EXECUTE FUNCTION lumen_photo_refresh();
CREATE TRIGGER photo_ready AFTER INSERT OR UPDATE OF thumbnail_id,preview_id,metadata ON photos
 FOR EACH ROW WHEN (NEW.owner_project_id IS NULL) EXECUTE FUNCTION lumen_photo_refresh();
CREATE TRIGGER photo_owner_scope AFTER UPDATE OF active ON users
 FOR EACH ROW WHEN (OLD.active<>NEW.active) EXECUTE FUNCTION lumen_photo_refresh();
