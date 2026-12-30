-- First seek in the partial index of an enabled library. OFFSET 0 keeps
-- the file and history checks on just those keys, even on a full backlog.
{libraries}
SELECT library.actor_id,photo.id FROM libraries library CROSS JOIN LATERAL (
 SELECT f.id FROM (
    SELECT file_id FROM photo_analysis
    WHERE data_owner=library.data_owner
      AND (({part}='vector' AND vector IS NULL)
        OR ({part}='words' AND vector IS NOT NULL AND words IS NULL))
    ORDER BY file_id OFFSET 0
 ) missing
 CROSS JOIN LATERAL (SELECT * FROM files WHERE id=missing.file_id OFFSET 0) f
 {history}
 WHERE {open}
 LIMIT {each}
) photo
WHERE library.actor_id<>ALL($2)
ORDER BY photo.id
