-- Hold the original account/device authority through an approved Vault dispatch.
-- Match user -> device ordering used by device-group updates.
CREATE FUNCTION lumen_lock_vault_actor(device uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 PERFORM 1 FROM users WHERE id=lumen_uid() AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'vault actor revoked' USING ERRCODE='42501'; END IF;
 IF device IS NOT NULL THEN
  PERFORM 1 FROM devices d WHERE d.id=device AND d.user_id=lumen_uid() AND NOT d.revoked
  AND ARRAY['tasks','vault_sync']::text[] <@ d.capabilities
  AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now()))
  FOR SHARE OF d;
  IF NOT FOUND THEN RAISE EXCEPTION 'vault device permission revoked' USING ERRCODE='42501'; END IF;
 END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_vault_actor(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_vault_actor(uuid) TO lumen_app;
