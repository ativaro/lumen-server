-- No existing credentials or data are changed. Only authenticated phones enrol.
CREATE TABLE mobile_renewals (
 device_id uuid PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 session_hash text NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
 token_hash text NOT NULL UNIQUE,
 previous_hash text,
 operation_id uuid,
 reply_cipher text,
 updated timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE mobile_renewals ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON mobile_renewals FROM PUBLIC, lumen_app;

CREATE OR REPLACE FUNCTION lumen_mobile_push_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'vault_sync'=ANY(d.capabilities)
 AND 'notifications'=ANY(d.capabilities) AND s.device_id=d.id AND s.mobile_id IS NOT NULL
 AND s.user_id=p.user_id AND (s.expires>clock_timestamp() OR EXISTS(
 SELECT 1 FROM mobile_renewals r WHERE r.device_id=d.id AND r.user_id=p.user_id AND r.session_hash=s.token_hash))
$$;

CREATE OR REPLACE FUNCTION lumen_mobile_notification_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'notifications'=ANY(d.capabilities)
 AND s.device_id=d.id AND s.mobile_id IS NOT NULL AND s.user_id=p.user_id
 AND (s.expires>clock_timestamp() OR EXISTS(
 SELECT 1 FROM mobile_renewals r WHERE r.device_id=d.id AND r.user_id=p.user_id AND r.session_hash=s.token_hash))
$$;
