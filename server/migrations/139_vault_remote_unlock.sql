CREATE TABLE vault_unlock_requests (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 version_id uuid NOT NULL,
 requester_session text NOT NULL,
 requester_device uuid, requester_revision integer,
 requester_label text NOT NULL, public_key text NOT NULL, nonce text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','approved','declined','cancelled','consumed','expired')),
 ciphertext bytea CHECK(ciphertext IS NULL OR octet_length(ciphertext)=384),
 approver_session text,
 approver_device uuid, approver_revision integer,
 created timestamptz NOT NULL DEFAULT clock_timestamp(),
 expires timestamptz NOT NULL DEFAULT clock_timestamp()+interval '2 minutes',
 CHECK((state='approved')=(ciphertext IS NOT NULL))
);
CREATE INDEX vault_unlock_owner_created ON vault_unlock_requests(user_id,created DESC);
CREATE INDEX vault_unlock_expiry ON vault_unlock_requests(expires);
ALTER TABLE vault_unlock_requests ENABLE ROW LEVEL SECURITY;
CREATE POLICY vault_unlock_owner ON vault_unlock_requests USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON vault_unlock_requests TO lumen_app;

-- Keep session/device tables private; callers prove the exact cookie session within their RLS account.
CREATE FUNCTION lumen_vault_unlock_session(proof text, expected_origin text)
RETURNS TABLE(device_id uuid, device_kind text, permissions_revision integer, label text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 session_device uuid;
 session_mobile uuid;
 session_expiry timestamptz;
 grant_row devices%ROWTYPE;
BEGIN
 SELECT s.device_id,s.mobile_id,s.expires INTO session_device,session_mobile,session_expiry FROM sessions s JOIN users u ON u.id=s.user_id
 WHERE s.token_hash=proof AND s.user_id=lumen_uid() AND u.active
 AND s.expires>clock_timestamp() FOR SHARE OF s,u;
 IF NOT FOUND THEN RETURN; END IF;
 IF session_device IS NULL THEN
  IF session_expiry<=clock_timestamp() THEN RETURN; END IF;
  RETURN QUERY SELECT NULL::uuid,NULL::text,NULL::integer,'Lumen Browser'::text;
  RETURN;
 END IF;
 SELECT d.* INTO grant_row FROM devices d WHERE d.id=session_device
 AND d.user_id=lumen_uid() AND NOT d.revoked AND 'vault_sync'=ANY(d.capabilities) FOR SHARE OF d;
 IF NOT FOUND THEN RETURN; END IF;
 IF grant_row.kind='mobile' AND session_mobile IS DISTINCT FROM session_device THEN RETURN; END IF;
 IF grant_row.kind='desktop' THEN
  PERFORM 1 FROM desktop_app_logins a WHERE a.session_hash=proof AND a.device_id=session_device
  AND a.user_id=lumen_uid() AND a.consumed AND a.app='vault' AND a.origin=expected_origin
  AND a.permissions_revision=grant_row.permissions_revision FOR SHARE OF a;
  IF NOT FOUND THEN RETURN; END IF;
 END IF;
 IF session_expiry<=clock_timestamp() THEN RETURN; END IF;
 RETURN QUERY SELECT grant_row.id,grant_row.kind,grant_row.permissions_revision,grant_row.name;
END $$;
REVOKE ALL ON FUNCTION lumen_vault_unlock_session(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_vault_unlock_session(text,text) TO lumen_app;
