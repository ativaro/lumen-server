-- Reconnected sessions retain device_id but use a fresh QR grant as mobile_id.
-- Keep owner, current-session, capability and revision checks on the device binding.

CREATE OR REPLACE FUNCTION lumen_mobile_push_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'vault_sync'=ANY(d.capabilities)
 AND 'notifications'=ANY(d.capabilities) AND s.device_id=d.id AND s.mobile_id IS NOT NULL
 AND s.user_id=p.user_id AND s.expires>clock_timestamp()
$$;

CREATE OR REPLACE FUNCTION lumen_mobile_notification_session(proof text)
RETURNS TABLE(device_id uuid, device_kind text, permissions_revision integer)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT d.id,d.kind,d.permissions_revision FROM sessions s
 JOIN users u ON u.id=s.user_id JOIN devices d ON d.id=s.device_id AND d.user_id=s.user_id
 WHERE s.token_hash=proof AND s.user_id=lumen_uid() AND u.active AND s.expires>clock_timestamp()
 AND s.mobile_id IS NOT NULL AND d.kind='mobile' AND NOT d.revoked AND 'notifications'=ANY(d.capabilities)
 FOR SHARE OF s,u,d
$$;

CREATE OR REPLACE FUNCTION lumen_mobile_notification_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'notifications'=ANY(d.capabilities)
 AND s.device_id=d.id AND s.mobile_id IS NOT NULL AND s.user_id=p.user_id AND s.expires>clock_timestamp()
$$;
