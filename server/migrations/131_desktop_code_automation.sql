-- Durable automation delegates to the paired device, never an expired UI cookie.
ALTER TABLE code_block_triggers ADD COLUMN device_revision integer
 CHECK(device_revision IS NULL OR (device_revision>0 AND device_id IS NOT NULL));

CREATE FUNCTION lumen_lock_code_workflow_device(device uuid, expected_revision integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE actual_revision integer;
BEGIN
 PERFORM lumen_lock_desktop_device(device,'code');
 SELECT permissions_revision INTO actual_revision FROM devices
 WHERE id=device AND user_id=lumen_uid() AND kind='desktop' AND NOT revoked FOR SHARE;
 IF NOT FOUND OR (expected_revision IS NOT NULL AND actual_revision<>expected_revision) THEN
  RAISE EXCEPTION 'code workflow permission revoked' USING ERRCODE='42501';
 END IF;
 RETURN actual_revision;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_workflow_device(uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_workflow_device(uuid,integer) TO lumen_app;
