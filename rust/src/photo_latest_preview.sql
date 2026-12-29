-- A task belongs to just one of these kinds. Keep one result per task even
-- when several entries in the same import refer to this file.
SELECT id FROM (
 SELECT id,state,created FROM tasks
 WHERE media_file=$1 AND kind IN ('photo_process','photo_analyze','photo_ocr')
 UNION ALL
 SELECT id,state,created FROM tasks WHERE kind='photo_import'
 AND photo_import_id=ANY(ARRAY(SELECT import_id FROM photo_import_items WHERE file_id=$1))
) t
WHERE NOT $2 OR state IN ('queued','running','paused','pause_requested')
ORDER BY (state IN ('queued','running','paused','pause_requested')) DESC,created DESC,id DESC
LIMIT 1
