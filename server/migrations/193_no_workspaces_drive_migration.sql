-- no-workspaces: the Drive binding migration and Mobile review/adopt of pre-cutover uploads are retired.
-- Only functions change; drive_binding_receipts and every row in it stay as historical data.
DROP FUNCTION IF EXISTS public.lumen_drive_migration_moved(lumen_data_owner);
DROP FUNCTION IF EXISTS public.lumen_drive_migration_busy(lumen_data_owner,uuid[]);
DROP FUNCTION IF EXISTS public.lumen_lock_mobile_upload(uuid,text,integer,uuid,jsonb);

-- A resumed Mobile upload remains bound to its current cookie and device grant.
CREATE OR REPLACE FUNCTION public.lumen_lock_mobile_upload(device uuid,csrf_value text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.lumen_lock_mobile(device,'drive');
 PERFORM 1 FROM public.devices d JOIN public.sessions s ON s.device_id=d.id
 WHERE d.id=device AND d.user_id=public.lumen_uid() AND s.user_id=public.lumen_uid()
  AND s.csrf=csrf_value AND s.expires>clock_timestamp() FOR SHARE OF d,s;
 IF NOT FOUND THEN
  RAISE EXCEPTION 'Mobile upload session or device grant changed' USING ERRCODE='42501';
 END IF;
END $$;
REVOKE ALL ON FUNCTION public.lumen_lock_mobile_upload(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lumen_lock_mobile_upload(uuid,text) TO lumen_app;
