-- Step 1, Lumen open, no other booking unfinished. Drops the copies of earlier bookings, then prints
-- {"bytes" : <size of lumen>, "pg_dump" : <true while a backup reads lumen>}.
-- Also taken after a way back, asked for the booking 000000000000 that nobody has: the data of the version that failed,
-- which can be what filled the disk, then goes too.
-- Done only with exit 0 AND that JSON as the last line. SQL cannot see the disk: afterwards `df -Pk /var/lib/postgresql` in the same pod.
--   kubectl exec <db pod> -- sh -c 'printf %s "$1" | "$0" -X -q -At -v ON_ERROR_STOP=1 -U lumen -d postgres -v booking="$2"' psql "$(cat step-1-check.sql)" <12 hex>
-- The script is an argument, not the input of the call: psql holds a lock, and the end of an input may never arrive.
\set ON_ERROR_STOP on
SELECT :'booking' ~ '^[0-9a-f]{12}$' AS valid \gset
\if :valid
\else
  DO $$ BEGIN RAISE 'booking must be 12 lowercase hex digits'; END $$;
\endif
-- One step at a time: a call that lost its client keeps running in the pod, the repeated one waits for it.
SELECT pg_advisory_lock(hashtext('lumen-update')) AS locked \gset
SELECT format('DROP DATABASE %I WITH (FORCE)', datname) FROM pg_database
  WHERE datname ~ '^lumen_update_[0-9a-f]{12}_(before|failed)$' AND datname !~ :'booking' \gexec
SELECT json_build_object('bytes', pg_database_size('lumen'),
  'pg_dump', EXISTS (SELECT FROM pg_stat_activity WHERE datname = 'lumen' AND application_name = 'pg_dump'));
