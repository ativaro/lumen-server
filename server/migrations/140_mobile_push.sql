CREATE TABLE mobile_push_tokens (
 device_id uuid PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 session_hash text NOT NULL,
 permissions_revision integer NOT NULL,
 token_cipher text,
 revision bigint NOT NULL DEFAULT 0 CHECK(revision>=0),
 updated timestamptz NOT NULL DEFAULT clock_timestamp()
);
ALTER TABLE mobile_push_tokens ENABLE ROW LEVEL SECURITY;
CREATE POLICY mobile_push_owner ON mobile_push_tokens USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON mobile_push_tokens TO lumen_app;

CREATE FUNCTION lumen_mobile_push_recipients() RETURNS TABLE(device_id uuid, token_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT p.device_id,p.token_cipher FROM mobile_push_tokens p
 JOIN devices d ON d.id=p.device_id AND d.user_id=p.user_id
 JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash
 WHERE p.token_cipher IS NOT NULL AND p.user_id=lumen_uid() AND u.active AND NOT d.revoked AND d.kind='mobile'
 AND d.permissions_revision=p.permissions_revision AND 'vault_sync'=ANY(d.capabilities)
 AND 'notifications'=ANY(d.capabilities) AND s.device_id=d.id AND s.mobile_id=d.id
 AND s.user_id=p.user_id AND s.expires>clock_timestamp()
$$;
REVOKE ALL ON FUNCTION lumen_mobile_push_recipients() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_mobile_push_recipients() TO lumen_app;
