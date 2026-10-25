-- Immutable per-run authority. Existing runs keep their original build contract.
ALTER TABLE code_project_runs ADD COLUMN mode text NOT NULL DEFAULT 'build'
 CHECK(mode IN ('plan','build'));
ALTER TABLE code_project_runs ADD COLUMN seed_run_id uuid REFERENCES code_project_runs(id);
-- Existing column-level UPDATE grants deliberately do not include mode.
