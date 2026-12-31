), picks AS MATERIALIZED (
    SELECT array_agg(id) AS ids FROM page
), import_items AS MATERIALIZED (
    SELECT file_id,import_id FROM photo_import_items WHERE file_id=ANY((SELECT ids FROM picks)::uuid[])
), task_ids AS MATERIALIZED (
    -- Keep task visibility separate from page joins: selective searches otherwise rescan RLS per photo.
    SELECT t.id,t.media_file AS file_id,t.state,t.error,t.created,
           CASE WHEN t.kind IN ('photo_analyze','photo_ocr') THEN t.title END AS title FROM tasks t
    WHERE t.kind IN ('photo_process','photo_analyze','photo_ocr') AND t.media_file=ANY((SELECT ids FROM picks)::uuid[])
    UNION ALL
    SELECT t.id,i.file_id,t.state,t.error,t.created,NULL FROM import_items i JOIN tasks t ON t.photo_import_id=i.import_id AND t.kind='photo_import'
), status AS (
    SELECT DISTINCT ON (file_id) file_id,jsonb_build_object('id',id,'state',state,'error',error)
        || CASE WHEN title IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('title',title) END AS task
    FROM task_ids ORDER BY file_id,(state IN ('queued','running','paused','pause_requested')) DESC,created DESC,id DESC
), movies AS MATERIALIZED (
    SELECT folder_id,id,name,created FROM files
    WHERE current AND NOT trashed AND purpose='user' AND mime='video/quicktime'
    AND folder_id=ANY(ARRAY(SELECT folder_id FROM page WHERE mime IN ('image/jpeg','image/heic','image/heif')))
), pairs AS (
    -- Both come from the page and the movies alone; a folder has one owner (files_folder_owner).
    SELECT DISTINCT ON (p.id) p.id,v.id AS video FROM page p
    JOIN movies v ON v.folder_id=p.folder_id
    AND lower(v.name)=lower(regexp_replace(p.name,'[.][^.]+$','')) || '.mov'
    WHERE p.mime IN ('image/jpeg','image/heic','image/heif') ORDER BY p.id,v.created DESC,v.id DESC
)
SELECT to_jsonb(p) || jsonb_build_object('task',s.task,'live_video_id',pairs.video)
 || CASE WHEN r.folder_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('shared_by',r.shared_by,
   'shared_folder',r.root_id,'metadata',d.metadata,'width',d.width,'height',d.height,
   'processed_at',d.processed_at,'ready',d.thumbnail_id IS NOT NULL,'task',NULL) END
FROM page p LEFT JOIN status s ON s.file_id=p.id LEFT JOIN pairs ON pairs.id=p.id
LEFT JOIN (SELECT DISTINCT ON(folder_id) folder_id,shared_by,root_id FROM lumen_photo_shares()
           WHERE visible ORDER BY folder_id,(root_id=folder_id) DESC,root_id) r ON r.folder_id=p.folder_id
LEFT JOIN LATERAL (SELECT * FROM lumen_photo_data WHERE file_id=p.id AND r.folder_id IS NOT NULL LIMIT 1) d ON true
ORDER BY p.display_time DESC,p.id DESC
