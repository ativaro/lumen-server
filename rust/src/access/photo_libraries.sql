WITH folders AS MATERIALIZED (
 {folders}
), libraries AS MATERIALIZED (
 SELECT l.data_owner,l.owner_user_id,l.owner_project_id,l.auto_analysis,manager.id AS actor_id
 FROM photo_libraries l CROSS JOIN LATERAL (
  -- A personal library can only have its owner as manager. A project can have additional managers (157).
  SELECT u.id FROM users u
  WHERE u.active AND (l.owner_project_id IS NOT NULL OR u.id=l.owner_user_id)
  AND lumen_data_actor_role(l.data_owner,u.id)='manager'
  ORDER BY (u.id=l.owner_user_id) DESC,u.id LIMIT 1
 ) manager
 WHERE l.enabled AND ({part}='preview' OR l.auto_analysis)
)
