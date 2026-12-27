-- Step 3, no pod of the application exists any more, after "changed": lumen goes aside and the copy takes its name, in
-- one transaction. Done only with exit 0 AND the last line "restored". Safe to run again until the caller has noted that
-- line: after it, step 1 drops the failed one, and this step would find neither.
--   kubectl exec <db pod> -- sh -c 'printf %s "$1" | "$0" -X -q -At -v ON_ERROR_STOP=1 -U lumen -d postgres -v booking="$2"' psql "$(cat step-3-back.sql)" <12 hex>
-- The script is an argument, not the input of the call: psql holds a lock, and the end of an input may never arrive.
\set ON_ERROR_STOP on
SELECT :'booking' ~ '^[0-9a-f]{12}$' AS valid \gset
\if :valid
\else
  DO $$ BEGIN RAISE 'booking must be 12 lowercase hex digits'; END $$;
\endif
\set copy lumen_update_ :booking _before
\set failed lumen_update_ :booking _failed
SELECT pg_advisory_lock(hashtext('lumen-update')) AS locked \gset
-- Done means both: the failed one is there and the copy is gone. With both there, the rename below fails loudly.
SELECT EXISTS (SELECT FROM pg_database WHERE datname = :'failed')
  AND NOT EXISTS (SELECT FROM pg_database WHERE datname = :'copy') AS done \gset
\if :done
\else
  SELECT EXISTS (SELECT FROM pg_database WHERE datname = :'copy' AND datconnlimit <> -2) AS whole \gset
  \if :whole
  \else
    DO $$ BEGIN RAISE 'there is no whole copy to go back to'; END $$;
  \endif
  -- RENAME holds the database lock and waits 5 s for sessions to leave, new logins queue behind it. A session
  -- that got in between and stays longer makes it fail with nothing renamed; the caller tries again.
  SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity
    WHERE datname IN ('lumen', :'copy') \g /dev/null
  BEGIN;
  ALTER DATABASE lumen RENAME TO :"failed";
  ALTER DATABASE :"copy" RENAME TO lumen;
  COMMIT;
\endif
\echo restored
