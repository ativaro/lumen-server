-- „Nur beim nächsten Mal“ is no longer Lumen's wakes alone: a routine of the person that waits for news may end with
-- its first run (the protocol of one meeting). Everything else a wake has stays a wake's. Additive: one check
-- loosened; no row changes.
ALTER TABLE routines
 DROP CONSTRAINT routines_wake_check,
 ADD CONSTRAINT routines_wake_check CHECK(
  (origin='lumen' AND wake_conversation IS NOT NULL)
  OR (origin='person' AND wake_conversation IS NULL AND until IS NULL AND chain='[]'::jsonb
   AND NOT after_foreign AND edited IS NULL AND resumed IS NULL AND pending='[]'::jsonb AND consumed='[]'::jsonb));
