-- Both the clock and the locked submission check the missing work and the latest attempt.
EXISTS (SELECT FROM photos p WHERE p.file_id=f.id)={analysis}
AND (NOT {analysis} OR (library.auto_analysis AND NOT EXISTS (SELECT FROM photo_analysis a WHERE a.file_id=f.id)))
AND NOT EXISTS (SELECT FROM tasks t WHERE t.media_file=f.id AND t.media_file IS NOT NULL
 AND t.kind IN ('photo_process','photo_analyze','photo_ocr') AND t.state IN ('queued','running','paused','pause_requested'))
AND ({analysis} OR NOT EXISTS (SELECT FROM tasks t WHERE t.kind='photo_import'
 AND t.photo_import_id=ANY(ARRAY(SELECT import_id FROM photo_import_items WHERE file_id=f.id))
 AND t.state NOT IN ('completed','failed','interrupted')))
AND (attempt.id IS NULL OR (attempt.state IN ('failed','interrupted','completed') AND NOT attempt.waiting))
