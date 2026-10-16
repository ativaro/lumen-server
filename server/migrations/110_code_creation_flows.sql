-- Plans are immutable within a routine revision; existing routines retain their behavior.
ALTER TABLE routines ADD COLUMN code_plan jsonb NOT NULL DEFAULT '{}';
CREATE TABLE code_flow_receipts(task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE);
ALTER TABLE code_flow_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_receipts ON code_flow_receipts FOR ALL USING(EXISTS(SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=lumen_uid()));
GRANT SELECT,INSERT ON code_flow_receipts TO lumen_app;
