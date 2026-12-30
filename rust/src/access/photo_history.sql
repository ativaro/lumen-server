-- Latest attempt for the missing part of this photo. A manual attempt starts the count over.
LEFT JOIN LATERAL (
 SELECT last_job.*,
  CASE WHEN state NOT IN ('failed','interrupted') THEN false
       WHEN attempts<3 THEN now()-updated < greatest(1,attempts)*interval '1 minute'
       WHEN now()-updated < interval '24 hours' THEN true
       -- Compare elapsed days to 2^(attempts-3) without constructing an overflowing interval.
       ELSE log(2,extract(epoch FROM now()-updated)/86400) < attempts-3 END AS waiting
 FROM (
  SELECT t.id,t.state,t.error,t.updated,
   CASE WHEN t.state IN ('failed','interrupted') THEN (
    SELECT count(*) FROM tasks retry
    WHERE retry.media_file=f.id AND retry.kind=t.kind AND retry.photo_background
     AND retry.state IN ('failed','interrupted')
     AND retry.created>coalesce((SELECT max(m.created) FROM tasks m
      WHERE m.media_file=f.id AND m.kind=t.kind AND NOT m.photo_background),'-infinity')
   ) ELSE 0 END AS attempts
  FROM tasks t WHERE t.media_file=f.id AND t.kind=CASE WHEN {part}<>'preview' THEN 'photo_analyze' ELSE 'photo_process' END
  ORDER BY t.created DESC,t.id DESC LIMIT 1
 ) last_job
) attempt ON true
