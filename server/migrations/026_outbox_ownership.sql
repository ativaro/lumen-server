ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
CREATE POLICY outbox_owner ON outbox FOR ALL USING(EXISTS(SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=current_setting('lumen.user_id',true)::uuid)) WITH CHECK(EXISTS(SELECT 1 FROM tasks t WHERE t.id=task_id AND t.actor_id=current_setting('lumen.user_id',true)::uuid));
GRANT SELECT,UPDATE ON outbox TO lumen_app;
