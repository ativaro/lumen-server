CREATE FUNCTION lumen_inbox_analysis_device(device uuid, expected integer DEFAULT NULL) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE actual integer;
BEGIN
 SELECT d.permissions_revision INTO actual FROM public.devices d JOIN public.users u ON u.id=d.user_id
 WHERE d.id=device AND d.user_id=public.lumen_uid() AND NOT d.revoked AND u.active
   AND 'inbox'=ANY(d.capabilities)
   AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM public.sessions s WHERE s.device_id=d.id AND s.expires>now()))
 FOR SHARE OF d,u;
 IF actual IS NULL OR (expected IS NOT NULL AND actual!=expected) THEN
  RAISE EXCEPTION 'Inbox device permission changed' USING ERRCODE='42501';
 END IF;
 RETURN actual;
END $$;
REVOKE ALL ON FUNCTION lumen_inbox_analysis_device(uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_inbox_analysis_device(uuid,integer) TO lumen_app;
