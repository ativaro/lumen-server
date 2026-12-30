WITH visible AS MATERIALIZED (SELECT f.id,f.data_owner,f.name,f.mime,coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS moment,
 a.file_id IS NOT NULL AS analyzed,a.categories
 FROM files f LEFT JOIN photo_analysis a ON a.file_id=f.id
 WHERE f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))),
remaining AS MATERIALIZED (
 SELECT f.id,f.name,attempt.id AS task_id,attempt.state,attempt.error,attempt.updated,
 coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) AS can_write,
 CASE WHEN NOT coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) THEN 'read_only'
      WHEN NOT library.auto_analysis THEN 'disabled'
      WHEN attempt.state IN ('paused','pause_requested') THEN 'paused'
      WHEN attempt.state IN ('cancelled','queued','running') THEN attempt.state
      WHEN attempt.attempts>=3 THEN 'failed'
      WHEN attempt.waiting THEN 'retry_waiting'
      ELSE 'pending' END AS status
 FROM visible f JOIN photo_libraries library ON library.data_owner=f.data_owner {history}
 WHERE f.mime NOT LIKE 'video/%' AND NOT f.analyzed
)
SELECT jsonb_build_object(
 'total',(SELECT count(*) FROM visible WHERE mime NOT LIKE 'video/%'),
 'analyzed',(SELECT count(*) FROM visible f WHERE f.analyzed AND f.mime NOT LIKE 'video/%'),
 'pending',coalesce((SELECT jsonb_agg(id) FROM (SELECT f.id FROM visible f WHERE f.mime NOT LIKE 'video/%' AND f.data_owner IN (SELECT data_owner FROM photo_libraries WHERE lumen_data_role(data_owner) IN ('manager','editor')) AND NOT f.analyzed AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_analyze' AND t.state IN ('queued','running')) ORDER BY f.moment DESC,f.id DESC LIMIT 10) s),'[]'),
 'tasks',coalesce((SELECT jsonb_agg(to_jsonb(s)) FROM (SELECT t.id,t.state,t.error,t.media_file FROM tasks t JOIN visible f ON f.id=t.media_file WHERE t.kind='photo_analyze' ORDER BY t.created DESC,t.id DESC LIMIT 10) s),'[]'),
 'automatic',(SELECT jsonb_build_object('total',count(*),'enabled',count(*) FILTER(WHERE auto_analysis)) FROM photo_libraries WHERE enabled AND lumen_photo_contains(data_owner,folder_id)),
 'analysis',coalesce((SELECT jsonb_object_agg(status,n) FROM (SELECT status,count(*) n FROM remaining GROUP BY status)s),'{}'),
 'retry',coalesce((SELECT jsonb_agg(to_jsonb(s)) FROM (SELECT task_id AS id,id AS media_file,name,state,error,can_write FROM remaining WHERE state IN ('failed','interrupted','cancelled') ORDER BY updated DESC,task_id DESC LIMIT 10) s),'[]'),
 'categories',coalesce((SELECT jsonb_agg(to_jsonb(s)) FROM (SELECT c->>'category' AS key,count(*) AS count,(array_agg(f.id ORDER BY f.moment DESC,f.id DESC))[1] AS cover_id FROM visible f CROSS JOIN LATERAL jsonb_array_elements(f.categories) c GROUP BY c->>'category')s),'[]')
)
