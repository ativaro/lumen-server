-- A routine of the person carries the mark of its text too, as a wake does: `after_foreign` says that a run which had
-- read what is not hers, or a program on a paired computer, wrote the text (rust/src/routines.rs).
-- Additive: one check loosened, one column added; no row changes.
ALTER TABLE routines
 DROP CONSTRAINT routines_wake_check,
 ADD CONSTRAINT routines_wake_check CHECK(
  (origin='lumen' AND wake_conversation IS NOT NULL)
  OR (origin='person' AND wake_conversation IS NULL AND until IS NULL AND chain='[]'::jsonb
   AND edited IS NULL AND resumed IS NULL AND pending='[]'::jsonb AND consumed='[]'::jsonb));

-- A saved flow says the other side: `surely_hers` is written where the flow is made, true where its maker had read
-- nothing that is not hers, and a run that had read it takes it away where it writes more of the flow than the
-- instructions of its Lumen steps (those are listed in `definition.foreign_steps`). What was there before says nothing
-- and stays in doubt (rust/src/code_writes.rs).
ALTER TABLE code_library ADD COLUMN surely_hers boolean NOT NULL DEFAULT false;
