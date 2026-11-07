), picks AS MATERIALIZED (
    SELECT array_agg(id) AS ids FROM page
), import_items AS MATERIALIZED (
    SELECT file_id,import_id FROM photo_import_items WHERE file_id=ANY((SELECT ids FROM picks)::uuid[])
), candidates AS MATERIALIZED (
    -- Apply task visibility once per page even when a selective search changes the planner estimate.
    SELECT t.id,t.media_file,t.photo_import_id,t.kind,t.state,t.error,t.created FROM tasks t
    WHERE (t.kind IN ('photo_process','photo_analyze','photo_ocr') AND t.media_file=ANY((SELECT ids FROM picks)::uuid[]))
       OR (t.kind='photo_import' AND t.photo_import_id IN (SELECT import_id FROM import_items))
), task_ids AS (
    SELECT t.id,t.media_file AS file_id,t.state,t.error,t.created FROM candidates t WHERE t.kind!='photo_import'
    UNION ALL
    SELECT t.id,i.file_id,t.state,t.error,t.created FROM import_items i JOIN candidates t ON t.photo_import_id=i.import_id AND t.kind='photo_import'
), status AS (
    SELECT DISTINCT ON (file_id) file_id,jsonb_build_object('id',id,'state',state,'error',error) AS task
    FROM task_ids ORDER BY file_id,(state IN ('queued','running','paused','pause_requested')) DESC,created DESC,id DESC
), movies AS MATERIALIZED (
    SELECT data_owner,folder_id,id,name,created FROM files
    WHERE current AND NOT trashed AND purpose='user' AND mime='video/quicktime'
    AND folder_id IN (SELECT folder_id FROM page WHERE mime IN ('image/jpeg','image/heic','image/heif'))
), pairs AS (
    SELECT DISTINCT ON (f.id) f.id,v.id AS video FROM page p JOIN files f ON f.id=p.id
    JOIN movies v ON v.data_owner=f.data_owner AND v.folder_id=f.folder_id
    AND lower(v.name)=lower(regexp_replace(f.name,'[.][^.]+$','')) || '.mov'
    WHERE p.mime IN ('image/jpeg','image/heic','image/heif') ORDER BY f.id,v.created DESC,v.id DESC
)
SELECT to_jsonb(p) || jsonb_build_object('task',s.task,'live_video_id',pairs.video)
FROM page p LEFT JOIN status s ON s.file_id=p.id LEFT JOIN pairs ON pairs.id=p.id
ORDER BY p.created DESC,p.id DESC
