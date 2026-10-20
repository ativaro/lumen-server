-- Private coding bindings; these tables do not enable an engine or public API.
CREATE UNIQUE INDEX code_library_identity_owner ON code_library(id,owner_id);
CREATE UNIQUE INDEX coding_task_identity_actor ON tasks(id,actor_id);
CREATE TABLE code_project_repos (
 entry_id uuid PRIMARY KEY,
 owner_id uuid NOT NULL,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>0),
 snapshot jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(entry_id,owner_id),
 FOREIGN KEY(entry_id,owner_id) REFERENCES code_library(id,owner_id)
);
CREATE TABLE code_project_runs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 entry_id uuid NOT NULL,
 owner_id uuid NOT NULL,
 task_id uuid NOT NULL UNIQUE,
 generation integer NOT NULL CHECK(generation>0),
 entry_revision integer NOT NULL CHECK(entry_revision>0),
 repo_revision integer NOT NULL CHECK(repo_revision>0),
 idempotency_key text NOT NULL CHECK(length(idempotency_key) BETWEEN 1 AND 80),
 request_hash text NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 base_snapshot jsonb NOT NULL,
 result_snapshot jsonb,
 state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','completed','cancelled','failed','interrupted')),
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(owner_id,entry_id,idempotency_key),
 FOREIGN KEY(entry_id,owner_id) REFERENCES code_project_repos(entry_id,owner_id),
 FOREIGN KEY(task_id,owner_id) REFERENCES tasks(id,actor_id)
);
CREATE UNIQUE INDEX one_active_code_project_run ON code_project_runs(entry_id) WHERE state IN ('queued','running');
ALTER TABLE code_project_repos ENABLE ROW LEVEL SECURITY;
ALTER TABLE code_project_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_repo_private ON code_project_repos FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
  SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.owner_id=lumen_uid() AND e.kind='code' AND NOT e.archived));
CREATE POLICY code_run_read ON code_project_runs FOR SELECT
 USING(owner_id=lumen_uid() AND lumen_code_account_active());
CREATE POLICY code_run_insert ON code_project_runs FOR INSERT
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
  SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=lumen_uid() AND t.generation=code_project_runs.generation));
-- Bindings remain immutable through column grants; stale runs may only become terminal.
CREATE POLICY code_run_update ON code_project_runs FOR UPDATE
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
  SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=lumen_uid()
  AND (t.generation=code_project_runs.generation OR code_project_runs.state IN ('cancelled','failed','interrupted'))));
GRANT SELECT,INSERT ON code_project_repos,code_project_runs TO lumen_app;
GRANT UPDATE(revision,snapshot,updated) ON code_project_repos TO lumen_app;
GRANT UPDATE(state,result_snapshot,updated) ON code_project_runs TO lumen_app;
