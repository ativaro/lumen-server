-- Recheck the chosen step in both the clock and the submitting transaction.
EXISTS (SELECT FROM photos p WHERE p.file_id=f.id)=({part}<>'preview')
AND ({part}='preview' OR (library.auto_analysis AND CASE {part}
 WHEN 'analysis' THEN NOT EXISTS (SELECT FROM photo_analysis a WHERE a.file_id=f.id)
 WHEN 'vector' THEN EXISTS (SELECT FROM photo_analysis a WHERE a.file_id=f.id AND a.vector IS NULL)
 WHEN 'words' THEN EXISTS (SELECT FROM photo_analysis a WHERE a.file_id=f.id AND a.vector IS NOT NULL AND a.words IS NULL)
 ELSE false END))
AND NOT EXISTS (SELECT FROM tasks t WHERE t.media_file=f.id AND t.media_file IS NOT NULL
 AND t.kind IN ('photo_process','photo_analyze','photo_ocr') AND t.state IN ('queued','running','paused','pause_requested'))
AND ({part}<>'preview' OR NOT EXISTS (SELECT FROM tasks t WHERE t.kind='photo_import'
 AND t.photo_import_id=ANY(ARRAY(SELECT import_id FROM photo_import_items WHERE file_id=f.id))
 AND t.state NOT IN ('completed','failed','interrupted')))
AND (attempt.id IS NULL OR (attempt.state IN ('failed','interrupted','completed') AND NOT attempt.waiting))
