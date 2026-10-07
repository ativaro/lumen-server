ALTER TABLE routines ADD COLUMN source_ids jsonb NOT NULL DEFAULT '[]';
CREATE TABLE routine_findings (
 routine_id uuid NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 key text NOT NULL, title text NOT NULL, detail text NOT NULL,
 due timestamptz, due_notified boolean NOT NULL DEFAULT false,
 active boolean NOT NULL DEFAULT true, updated timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(routine_id,key)
);
ALTER TABLE routine_findings ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_findings ON routine_findings FOR ALL
 USING(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()))
 WITH CHECK(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON routine_findings TO lumen_app;
ALTER TABLE notifications ADD COLUMN visible_after timestamptz NOT NULL DEFAULT now();
