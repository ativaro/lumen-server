ALTER TABLE devices ADD COLUMN kind text NOT NULL DEFAULT 'desktop' CHECK(kind IN ('desktop','mobile'));
ALTER TABLE sessions ADD COLUMN device_id uuid REFERENCES devices(id) ON DELETE CASCADE;
ALTER TABLE sessions ADD COLUMN revoke_hash text UNIQUE;
CREATE INDEX sessions_mobile_device ON sessions(device_id) WHERE device_id IS NOT NULL;

-- Preserve existing QR sessions without inventing a usable bridge credential.
INSERT INTO devices(id,user_id,name,token_hash,capabilities,kind,created,revoked,disconnected_at)
SELECT mobile_id,user_id,'Lumen Mobile','mobile-session:'||mobile_id::text,
 ARRAY['notes','memory','memory_sync','drive','photos','vault_sync','tasks','artifacts'],
 'mobile',created,expires<=now(),CASE WHEN expires<=now() THEN expires END
FROM sessions WHERE mobile_id IS NOT NULL ON CONFLICT(id) DO NOTHING;
UPDATE sessions SET device_id=mobile_id WHERE mobile_id IS NOT NULL;

CREATE FUNCTION lumen_lock_mobile(device uuid, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 PERFORM 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=device
 AND d.user_id=lumen_uid() AND d.kind='mobile' AND NOT d.revoked AND u.active
 AND EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now())
 AND area=ANY(d.capabilities) FOR SHARE OF d,u;
 IF NOT FOUND THEN RAISE EXCEPTION 'mobile permission revoked' USING ERRCODE='42501'; END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_mobile(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_mobile(uuid,text) TO lumen_app;
