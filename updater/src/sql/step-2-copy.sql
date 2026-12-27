-- Step 2, no pod of the application exists any more, state not yet "changed". Copies lumen and gives the copy the same
-- rights and settings.
-- Safe to run again (it copies anew). Never after "changed": it would replace the good copy.
-- Done only with exit 0 AND the last line "copied": a cut-off call can end with exit 0 and say nothing.
-- Fails with lumen untouched while a pg_dump reads it, without disk space or without a free connection.
--   kubectl exec <db pod> -- sh -c 'printf %s "$1" | "$0" -X -q -At -v ON_ERROR_STOP=1 -U lumen -d postgres -v booking="$2"' psql "$(cat step-2-copy.sql)" <12 hex>
-- The script is an argument, not the input of the call: psql holds a lock, and the end of an input may never arrive.
\set ON_ERROR_STOP on
SELECT :'booking' ~ '^[0-9a-f]{12}$' AS valid \gset
\if :valid
\else
  DO $$ BEGIN RAISE 'booking must be 12 lowercase hex digits'; END $$;
\endif
\set copy lumen_update_ :booking _before
SELECT pg_advisory_lock(hashtext('lumen-update')) AS locked \gset
-- Always a fresh copy: before "changed" lumen is what counts, and a copy of an earlier try may be older.
SELECT format('DROP DATABASE %I WITH (FORCE)', datname) FROM pg_database WHERE datname = :'copy' \gexec
-- A backup is never cut off: with a pg_dump still there, CREATE DATABASE refuses and the caller tries again.
SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity
  WHERE datname = 'lumen' AND application_name <> 'pg_dump' \g /dev/null
-- COLLATION_VERSION: without it a database made by an older postgres image (other libc) cannot be a template.
SELECT format('CREATE DATABASE %I TEMPLATE lumen OWNER %I STRATEGY FILE_COPY %s', :'copy', pg_get_userbyid(datdba),
              'COLLATION_VERSION ' || quote_literal(datcollversion))
  FROM pg_database WHERE datname = 'lumen' \gexec
-- CREATE DATABASE copies the contents only. Rights on the database, limit, comment and settings follow here.
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC, %I', :'copy', pg_get_userbyid(datdba))
  FROM pg_database WHERE datname = 'lumen' AND datacl IS NOT NULL \gexec
SELECT format('GRANT %s ON DATABASE %I TO %s %s', a.privilege_type, :'copy',
              CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END,
              CASE WHEN a.is_grantable THEN 'WITH GRANT OPTION' END)
  FROM pg_database d, aclexplode(d.datacl) a WHERE d.datname = 'lumen' \gexec
SELECT format('ALTER DATABASE %I CONNECTION LIMIT %s', :'copy', datconnlimit) FROM pg_database WHERE datname = 'lumen' \gexec
SELECT format('COMMENT ON DATABASE %I IS %L', :'copy', shobj_description(oid, 'pg_database'))
  FROM pg_database WHERE datname = 'lumen' \gexec
-- Settings (ALTER DATABASE SET, ALTER ROLE IN DATABASE SET) are rows keyed by the database: copied as they are,
-- so no value has to be quoted again.
INSERT INTO pg_db_role_setting
  SELECT c.oid, s.setrole, s.setconfig FROM pg_db_role_setting s
    JOIN pg_database l ON l.oid = s.setdatabase AND l.datname = 'lumen'
    JOIN pg_database c ON c.datname = :'copy';
-- Only a copy that carries all of it counts.
SELECT count(*) = 2 AND count(DISTINCT facts) = 1 AS same FROM (
  SELECT jsonb_build_array(
      to_jsonb(d) - '{oid,datname,datacl,datfrozenxid,datminmxid}'::text[],
      ARRAY(SELECT a::text FROM unnest(coalesce(d.datacl, acldefault('d', d.datdba))) a ORDER BY 1),
      shobj_description(d.oid, 'pg_database'),
      ARRAY(SELECT (s.setrole, s.setconfig)::text FROM pg_db_role_setting s WHERE s.setdatabase = d.oid ORDER BY 1)) AS facts
    FROM pg_database d WHERE d.datname IN ('lumen', :'copy')) both_databases \gset
\if :same
  \echo copied
\else
  DO $$ BEGIN RAISE 'the copy does not carry the rights and settings of lumen'; END $$;
\endif
