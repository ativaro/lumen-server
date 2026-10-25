-- A resumed Mobile upload remains bound to its current cookie and device grant.
CREATE FUNCTION public.lumen_lock_mobile_upload(device uuid,csrf_value text,expected_revision integer DEFAULT NULL,receipt uuid DEFAULT NULL,expected_receipt jsonb DEFAULT NULL)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE revision_value integer;
BEGIN
 PERFORM public.lumen_lock_mobile(device,'drive');
 SELECT d.permissions_revision INTO revision_value FROM public.devices d JOIN public.sessions s ON s.device_id=d.id
 WHERE d.id=device AND d.user_id=public.lumen_uid() AND s.user_id=public.lumen_uid()
  AND s.csrf=csrf_value AND s.expires>clock_timestamp() FOR SHARE OF d,s;
 IF NOT FOUND OR (expected_revision IS NOT NULL AND revision_value<>expected_revision) THEN
  RAISE EXCEPTION 'Mobile upload session or device grant changed' USING ERRCODE='42501';
 END IF;
 IF receipt IS NOT NULL THEN
  PERFORM 1 FROM public.drive_binding_receipts r WHERE r.id=receipt
   AND r.user_id=public.lumen_uid() AND r.device_id=device AND r.result=expected_receipt FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Mobile upload receipt changed' USING ERRCODE='42501'; END IF;
 ELSIF expected_receipt IS NOT NULL THEN
  RAISE EXCEPTION 'Mobile upload receipt required' USING ERRCODE='42501';
 END IF;
 RETURN revision_value;
END $$;
REVOKE ALL ON FUNCTION public.lumen_lock_mobile_upload(uuid,text,integer,uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lumen_lock_mobile_upload(uuid,text,integer,uuid,jsonb) TO lumen_app;
