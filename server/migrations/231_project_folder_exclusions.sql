-- Einzelne Dateien eines verknüpften Drive-Ordners lassen sich aus einem Projekt lösen: eine Ausnahme je Projekt,
-- Ordnerzuordnung und Dateifamilie (alle Versionen der Datei). Additiv: bestehende Zuordnungen bleiben unverändert;
-- ohne Ausnahme gehören wie bisher alle Dateien des Ordners dazu. Entfällt die Ordnerzuordnung, entfallen ihre Ausnahmen.
CREATE TABLE project_folder_exclusions (
 project_id uuid NOT NULL,
 kind text NOT NULL DEFAULT 'folder' CHECK(kind='folder'),
 folder_id uuid NOT NULL,
 family uuid NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(project_id,folder_id,family),
 FOREIGN KEY(project_id,kind,folder_id) REFERENCES project_collection_links(project_id,kind,resource_id) ON DELETE CASCADE
);
ALTER TABLE project_folder_exclusions ENABLE ROW LEVEL SECURITY;
CREATE POLICY folder_exclusion_read ON project_folder_exclusions FOR SELECT USING(lumen_collection_role(project_id) IS NOT NULL);
CREATE POLICY folder_exclusion_write ON project_folder_exclusions FOR ALL
 USING(lumen_collection_role(project_id) IN ('manager','editor')) WITH CHECK(lumen_collection_role(project_id) IN ('manager','editor'));
GRANT SELECT,INSERT,DELETE ON project_folder_exclusions TO lumen_app;

-- The read fence: a file reached only through a folder from which it was excluded is no longer a project source.
CREATE OR REPLACE FUNCTION public.lumen_lock_project_source(project_id_value uuid, source_kind text, source_id uuid, source_revision integer)
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
 actor uuid := lumen_uid();
 source_record record;
 project_owner uuid;
 storage_id lumen_data_owner;
 source_storage lumen_data_owner;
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
  SELECT data_owner INTO source_record FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision;
  storage_id := source_record.data_owner;

 ELSIF source_kind='file' THEN
  SELECT data_owner INTO source_record FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision;
  storage_id := source_record.data_owner;

 ELSIF source_kind='conversation' THEN
  SELECT data_owner,conversation_id INTO source_record FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision;
  storage_id := source_record.data_owner;
  link_id := source_record.conversation_id;

 ELSE
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF (storage_id).user_id IS NULL THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(storage_id,false);

 IF source_kind='note' THEN
  SELECT data_owner INTO source_record FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision FOR SHARE;
  source_storage := source_record.data_owner;

 ELSIF source_kind='file' THEN
  SELECT data_owner,folder_id,family INTO source_record FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision FOR SHARE;
  source_storage := source_record.data_owner;
  folder_id_value := source_record.folder_id;
  source_family := source_record.family;

 ELSE
  SELECT data_owner,conversation_id INTO source_record FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision FOR SHARE;
  source_storage := source_record.data_owner;
  link_id := source_record.conversation_id;

 END IF;
 IF source_storage IS DISTINCT FROM storage_id THEN
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF source_kind='file' THEN
  -- Match the domain selector, then hold that exact anchor and link instance.
  SELECT a.id,l.created INTO anchor_id,anchor_created
  FROM project_collection_links l JOIN files a ON a.id=l.resource_id
  WHERE l.project_id=project_id_value AND l.kind='file'
  AND a.family=source_family AND a.data_owner=storage_id AND a.purpose='user' AND NOT a.trashed
  ORDER BY l.created,l.resource_id LIMIT 1;
  IF anchor_id IS NOT NULL THEN
   PERFORM 1 FROM files WHERE id=anchor_id AND family=source_family AND data_owner=storage_id
   AND purpose='user' AND NOT trashed FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='file' AND resource_id=anchor_id AND created=anchor_created FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM files f JOIN files a ON a.id=anchor_id
   JOIN project_collection_links l ON l.project_id=project_id_value AND l.kind='file' AND l.resource_id=a.id
   WHERE f.id=source_id AND f.version=source_revision AND f.current AND f.purpose='user' AND NOT f.trashed
   AND f.data_owner=storage_id AND f.family=source_family
   AND a.family=f.family AND a.data_owner=f.data_owner AND a.purpose='user' AND NOT a.trashed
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
   WHERE id=folder_id_value AND data_owner=storage_id AND NOT trashed FOR SHARE;
   EXIT WHEN NOT FOUND;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='folder' AND resource_id=folder_id_value FOR SHARE;
   IF FOUND AND NOT EXISTS(SELECT 1 FROM project_folder_exclusions
    WHERE project_id=project_id_value AND folder_id=folder_id_value AND family=source_family) THEN
    matched := true; EXIT;
   END IF;
   folder_id_value := parent_id_value;
  END LOOP;
 END IF;
 IF NOT matched THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
END $function$;
