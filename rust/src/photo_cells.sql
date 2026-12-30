-- One seek per distinct cell in each enabled library. Use the UUID columns:
-- under RLS, composite equality would leave a sort of the entire library.
WITH RECURSIVE cells AS (
    SELECT owner_user_id,owner_project_id,''::text AS cell FROM photo_libraries WHERE enabled AND
      ($1::text[] IS NULL OR data_owner=ANY(ARRAY(SELECT unnest($1::text[])::lumen_data_owner)))
    UNION ALL
    SELECT c.owner_user_id,c.owner_project_id,p.cell FROM cells c
    CROSS JOIN LATERAL (
        (SELECT cell FROM photos WHERE owner_user_id=c.owner_user_id
          AND c.owner_project_id IS NULL AND owner_project_id IS NULL AND cell>c.cell ORDER BY owner_project_id,cell LIMIT 1)
        UNION ALL
        (SELECT cell FROM photos WHERE owner_user_id=c.owner_user_id
          AND owner_project_id=c.owner_project_id AND cell>c.cell ORDER BY owner_project_id,cell LIMIT 1)
    ) p
)
SELECT DISTINCT cell FROM cells WHERE cell<>''
