-- pg_dump omits grants equivalent to PostgreSQL's defaults. Compare grants
-- independently of ordering, explicit defaults and installation-local OIDs.
SELECT jsonb_build_object(
  'schema', (SELECT max(version) FROM schema_migrations),
  'users', (SELECT count(*) FROM users),
  'files', (SELECT count(*) FROM files),
  'database', (SELECT jsonb_build_array(pg_get_userbyid(datdba), datconnlimit,
       ARRAY(SELECT a::text FROM unnest(coalesce(datacl, acldefault('d',datdba))) a ORDER BY 1),
       ARRAY(SELECT (CASE WHEN setrole<>0 THEN pg_get_userbyid(setrole) END, setconfig)::text
             FROM pg_db_role_setting WHERE setdatabase=d.oid ORDER BY 1))
       FROM pg_database d WHERE datname=current_database()),
  'relations', (SELECT jsonb_agg(jsonb_build_array(relname,pg_get_userbyid(relowner),
       relrowsecurity,relforcerowsecurity,
       ARRAY(SELECT a::text FROM unnest(coalesce(relacl,
         acldefault(CASE WHEN relkind='S' THEN 's'::"char" ELSE 'r'::"char" END, relowner))) a ORDER BY 1))
       ORDER BY relname)
       FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','S','v'))
)
