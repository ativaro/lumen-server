-- A routine or wake by the clock looks first, without a model (`rust/src/look.rs`): `check_command` runs on Lumen's
-- computer and only what it prints starts a run. `check_pending` is the look under way, `check_last` when it last
-- looked and what came of it. Only new, empty columns: the server before reads none of them.
ALTER TABLE routines
  ADD COLUMN check_command text NOT NULL DEFAULT '',
  ADD COLUMN check_pending jsonb,
  ADD COLUMN check_last jsonb;
