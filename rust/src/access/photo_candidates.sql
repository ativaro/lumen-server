-- What is open in every enabled library, oldest first: photos without a preview or, when $3 is analysis, without an analysis.
-- $2: the people who are not asked for. Each library is walked along files_space_feed and no further than {each}
-- photos. That limit stands beside the walk, so Postgres never sorts a whole import to name its first photo.
{libraries}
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
