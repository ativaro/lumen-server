-- Every commit with events woke every open stream, and each then read and checked rows that are not its person's:
-- with 70 people the database was busy with that. The notification now also says whom a commit can concern, and only
-- their streams read at once (rust/src/events.rs). Accounts are named only where the read rules of events leave
-- nobody else: personal rows that are neither a file nor a folder (shared Drive items cross owners). Anything else
-- names nobody, which wakes every stream as before. A notification gives no right: what a stream may read, and
-- reads, is unchanged. Only the function changes, no row.
CREATE OR REPLACE FUNCTION lumen_events_added() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 -- "<lowest new id>[ <account>...]". A notification takes less than 8000 bytes: past 200 accounts nobody is named.
 PERFORM pg_notify('lumen_events', min(id)::text || coalesce(
   CASE WHEN bool_and(owner_user_id IS NOT NULL AND owner_project_id IS NULL
                      AND kind NOT LIKE 'file.%' AND kind NOT LIKE 'folder.%')
         AND count(DISTINCT owner_user_id)<=200
        THEN ' ' || string_agg(DISTINCT owner_user_id::text, ' ') END, ''))
 FROM added HAVING count(*)>0;
 RETURN NULL;
END $$;
