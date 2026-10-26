CREATE TABLE inbox_mail_analyses (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 message_id uuid NOT NULL REFERENCES inbox_message_states(id),
 task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
 purpose text NOT NULL CHECK(purpose IN ('summary','reply','steps')),
 original_device uuid REFERENCES devices(id),
 device_revision bigint,
 automatic boolean NOT NULL DEFAULT false,
 preference_revision integer,
 notified boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_mail_analyses ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_analysis_private ON inbox_mail_analyses FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid()
 AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=lumen_uid())
 AND EXISTS(SELECT 1 FROM inbox_message_states m WHERE m.id=message_id AND m.owner_id=lumen_uid()));
GRANT SELECT,INSERT ON inbox_mail_analyses TO lumen_app;
GRANT UPDATE(notified) ON inbox_mail_analyses TO lumen_app;
CREATE INDEX inbox_analysis_message ON inbox_mail_analyses(owner_id,message_id,created DESC);
ALTER TABLE inbox_preferences ADD COLUMN processed_at timestamptz;
GRANT UPDATE(processed_at) ON inbox_preferences TO lumen_app;

ALTER TABLE inbox_account_processing ADD COLUMN monitored_at timestamptz;
CREATE INDEX inbox_waiting_message ON inbox_message_states(owner_id,(metadata->>'message_id')) WHERE wait_for_reply;
