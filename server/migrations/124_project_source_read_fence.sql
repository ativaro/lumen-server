-- Row locks for readers must not require the UPDATE policies of the content RLS.
CREATE FUNCTION lumen_lock_project_source(project_id_value uuid, source_kind text, source_id uuid, source_revision integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 actor uuid := lumen_uid();
 project_owner uuid;
 storage_id uuid;
 source_storage uuid;
 source_family uuid;
 anchor_id uuid;
 anchor_created timestamptz;
 link_id uuid := source_id;
 folder_id_value uuid;
 parent_id_value uuid;
 matched boolean := false;
BEGIN
 PERFORM 1 FROM users WHERE id=actor AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 SELECT owner_id INTO project_owner FROM project_collections WHERE id=project_id_value FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 IF project_owner<>actor THEN
  PERFORM 1 FROM project_collection_members WHERE project_id=project_id_value AND user_id=actor FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 END IF;

 IF source_kind='note' THEN
  SELECT workspace_id INTO storage_id FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision;
 ELSIF source_kind='file' THEN
  SELECT workspace_id INTO storage_id FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision;
 ELSIF source_kind='conversation' THEN
  SELECT workspace_id,conversation_id INTO storage_id,link_id FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision;
 ELSE
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF storage_id IS NULL THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=storage_id AND user_id=actor FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;

 IF source_kind='note' THEN
  SELECT workspace_id INTO source_storage FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision FOR SHARE;
 ELSIF source_kind='file' THEN
  SELECT workspace_id,folder_id,family INTO source_storage,folder_id_value,source_family FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision FOR SHARE;
 ELSE
  SELECT workspace_id,conversation_id INTO source_storage,link_id FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision FOR SHARE;
 END IF;
 IF source_storage IS DISTINCT FROM storage_id THEN
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF source_kind='file' THEN
  -- Match the domain selector, then hold that exact anchor and link instance.
  SELECT a.id,l.created INTO anchor_id,anchor_created
  FROM project_collection_links l JOIN files a ON a.id=l.resource_id
  WHERE l.project_id=project_id_value AND l.kind='file'
  AND a.family=source_family AND a.workspace_id=storage_id AND a.purpose='user' AND NOT a.trashed
  ORDER BY l.created,l.resource_id LIMIT 1;
  IF anchor_id IS NOT NULL THEN
   PERFORM 1 FROM files WHERE id=anchor_id AND family=source_family AND workspace_id=storage_id
   AND purpose='user' AND NOT trashed FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='file' AND resource_id=anchor_id AND created=anchor_created FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM files f JOIN files a ON a.id=anchor_id
   JOIN project_collection_links l ON l.project_id=project_id_value AND l.kind='file' AND l.resource_id=a.id
   WHERE f.id=source_id AND f.version=source_revision AND f.current AND f.purpose='user' AND NOT f.trashed
   AND f.workspace_id=storage_id AND f.family=source_family
   AND a.family=f.family AND a.workspace_id=f.workspace_id AND a.purpose='user' AND NOT a.trashed
   AND l.created=anchor_created;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   matched := true;
  END IF;
 ELSE
  PERFORM 1 FROM project_collection_links
  WHERE project_id=project_id_value AND kind=source_kind AND resource_id=link_id FOR SHARE;
  matched := FOUND;
 END IF;
 IF NOT matched AND source_kind='file' THEN
  FOR depth IN 1..32 LOOP
   EXIT WHEN folder_id_value IS NULL;
   SELECT parent_id INTO parent_id_value FROM file_folders
   WHERE id=folder_id_value AND workspace_id=storage_id AND NOT trashed FOR SHARE;
   EXIT WHEN NOT FOUND;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='folder' AND resource_id=folder_id_value FOR SHARE;
   IF FOUND THEN matched := true; EXIT; END IF;
   folder_id_value := parent_id_value;
  END LOOP;
 END IF;
 IF NOT matched THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_project_source(uuid,text,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_project_source(uuid,text,uuid,integer) TO lumen_app;
