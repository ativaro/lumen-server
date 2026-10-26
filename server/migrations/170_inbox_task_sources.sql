ALTER TABLE inbox_tasks ADD COLUMN source_id uuid REFERENCES inbox_message_states(id);
GRANT UPDATE(title,due,body_target,body_key,body_size,body_sha256,source_id) ON inbox_tasks TO lumen_app;
CREATE TABLE inbox_task_edits (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 task_id uuid NOT NULL REFERENCES inbox_tasks(id),
 expected_revision integer NOT NULL,
 fingerprint text NOT NULL,
 target_id text NOT NULL REFERENCES storage_targets(id),
 object_key text NOT NULL,
 body_size bigint NOT NULL,
 body_sha256 text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','published','conflict')),
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_task_edits ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_task_edit_private ON inbox_task_edits FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT ON inbox_task_edits TO lumen_app;
GRANT UPDATE(state) ON inbox_task_edits TO lumen_app;
