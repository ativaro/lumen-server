CREATE TABLE notification_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 proactive_push boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1)
);
ALTER TABLE notification_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_notification_preferences ON notification_preferences
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON notification_preferences TO lumen_app;

ALTER TABLE notifications ADD COLUMN proactive boolean NOT NULL DEFAULT false;
ALTER TABLE notifications ADD COLUMN push_pending boolean NOT NULL DEFAULT false;
CREATE INDEX notifications_pending_push ON notifications(id) WHERE push_pending;

-- Generic push registration needs notifications, independently of Vault access.
CREATE FUNCTION lumen_mobile_notification_session(proof text)
RETURNS TABLE(device_id uuid, device_kind text, permissions_revision integer)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT d.id,d.kind,d.permissions_revision FROM sessions s
 JOIN users u ON u.id=s.user_id JOIN devices d ON d.id=s.device_id AND d.user_id=s.user_id
 WHERE s.token_hash=proof AND s.user_id=lumen_uid() AND u.active AND s.expires>clock_timestamp()
 AND s.mobile_id=d.id AND d.kind='mobile' AND NOT d.revoked AND 'notifications'=ANY(d.capabilities)
 FOR SHARE OF s,u,d
$$;
REVOKE ALL ON FUNCTION lumen_mobile_notification_session(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_mobile_notification_session(text) TO lumen_app;

CREATE FUNCTION lumen_mobile_notification_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'notifications'=ANY(d.capabilities)
 AND s.device_id=d.id AND s.mobile_id=d.id AND s.user_id=p.user_id AND s.expires>clock_timestamp()
$$;
REVOKE ALL ON FUNCTION lumen_mobile_notification_recipients() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_mobile_notification_recipients() TO lumen_app;
