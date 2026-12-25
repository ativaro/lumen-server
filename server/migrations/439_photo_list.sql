-- The photo list reads one library space (personal, or one project) newest first and stops after the page.
-- The owner columns are plain uuids, so these comparisons may use an index under row security.
CREATE INDEX files_space_feed ON files(owner_user_id,owner_project_id,created DESC,id DESC)
 WHERE current AND purpose='user';
-- What a page looks up beside its photos: their imports, their tasks of any kind, the videos of live pairs.
CREATE INDEX photo_import_items_file ON photo_import_items(file_id);
CREATE INDEX tasks_media_file ON tasks(media_file) WHERE media_file IS NOT NULL;
CREATE INDEX files_folder_videos ON files(folder_id)
 WHERE current AND NOT trashed AND purpose='user' AND mime='video/quicktime';

-- The folders lumen_photo_contains answers true for, as one set: lists ask once instead of once per photo.
-- Same rule: a library the caller has a role on, and no trashed folder between it and the folder, 32 deep.
CREATE FUNCTION public.lumen_photo_folders() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 WITH RECURSIVE tree AS (
  SELECT f.id,f.data_owner,1 AS depth FROM photo_libraries l
  JOIN file_folders f ON f.id=l.folder_id AND f.data_owner=l.data_owner
  WHERE l.enabled AND NOT f.trashed AND lumen_data_role(l.data_owner) IS NOT NULL
  UNION ALL
  SELECT f.id,f.data_owner,t.depth+1 FROM tree t
  JOIN file_folders f ON f.parent_id=t.id AND f.data_owner=t.data_owner
  WHERE NOT f.trashed AND t.depth<32
 ) SELECT id FROM tree
$$;
REVOKE ALL ON FUNCTION public.lumen_photo_folders() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lumen_photo_folders() TO lumen_app;
