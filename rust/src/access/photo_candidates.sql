-- What is open in every enabled library, oldest first: photos without a preview or, with $3, without an analysis.
-- $2: the people who are not asked for. Each library is walked along files_space_feed and no further than {each}
-- photos. That limit stands beside the walk, so Postgres never sorts a whole import to name its first photo.
WITH folders AS MATERIALIZED (
 {folders}
), libraries AS MATERIALIZED (
 SELECT l.owner_user_id,l.owner_project_id,l.auto_analysis,manager.id AS actor_id
 FROM photo_libraries l CROSS JOIN LATERAL (
  -- A personal library can only have its owner as manager. A project can have additional managers (157).
  SELECT u.id FROM users u
  WHERE u.active AND (l.owner_project_id IS NOT NULL OR u.id=l.owner_user_id)
  AND lumen_data_actor_role(l.data_owner,u.id)='manager'
  ORDER BY (u.id=l.owner_user_id) DESC,u.id LIMIT 1
 ) manager
 WHERE l.enabled
)
SELECT library.actor_id,photo.id FROM libraries library CROSS JOIN LATERAL (
 (SELECT f.id,f.created FROM files f {history}
  WHERE library.owner_project_id IS NULL AND f.owner_project_id IS NULL AND {open}
  ORDER BY f.owner_project_id DESC,f.created,f.id LIMIT {each})
 UNION ALL
 (SELECT f.id,f.created FROM files f {history}
  WHERE f.owner_project_id=library.owner_project_id AND {open}
  ORDER BY f.owner_project_id DESC,f.created,f.id LIMIT {each})
) photo
WHERE library.actor_id<>ALL($2)
ORDER BY photo.created,photo.id
