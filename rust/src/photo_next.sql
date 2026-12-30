-- Continue along files_space_feed, never from the start of the library.
-- A gap longer than the clock's page hands selection back to the clock.
WITH nearby AS MATERIALIZED (
 (SELECT f.id,f.created FROM files f
 WHERE $5 IN ('preview','analysis') AND f.owner_user_id=$3 AND (CASE WHEN $4::uuid IS NULL THEN f.owner_project_id IS NULL ELSE f.owner_project_id=$4 END)
 AND f.current AND f.purpose='user'
 AND (f.created,f.id)>(SELECT created,id FROM files WHERE id=$2)
 ORDER BY f.created,f.id LIMIT 50)
 UNION ALL
 (SELECT a.file_id,NULL FROM photo_analysis a
  WHERE a.data_owner=(SELECT data_owner FROM files WHERE id=$2) AND a.file_id>$2
    AND (($5='vector' AND a.vector IS NULL) OR ($5='words' AND a.vector IS NOT NULL AND a.words IS NULL))
  ORDER BY a.data_owner,a.file_id LIMIT 50)
)
SELECT f.id,f.name FROM nearby n JOIN files f ON f.id=n.id
 JOIN photo_libraries library ON library.data_owner=f.data_owner
 {history}
 WHERE library.enabled AND lumen_data_role(f.data_owner)='manager'
 AND f.current AND f.purpose='user' AND NOT f.trashed AND f.mime=ANY($1) AND f.mime LIKE 'image/%'
 AND lumen_photo_contains(f.data_owner,f.folder_id)
 AND {due}
 AND NOT EXISTS(SELECT FROM tasks t WHERE t.media_file=$2 AND t.kind=$7 AND t.id<>$6
   AND ($5 IN ('preview','analysis') OR t.state IN ('queued','running','paused','pause_requested','failed','interrupted')))
 AND (attempt.id IS NULL OR attempt.updated < (SELECT created FROM tasks WHERE id=$6))
 ORDER BY n.created,n.id LIMIT 1 FOR SHARE OF f,library SKIP LOCKED
