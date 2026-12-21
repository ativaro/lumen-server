-- The attachment of a chat message: a phone or a chat window with the right "chat" may carry its own upload through.
-- Which file that may be (a new one in the person's own Drive, unless the device also has "drive") is judged by the
-- server with every part (rust/src/drive_upload/authority.rs). Only the two functions change, no stored row.
CREATE OR REPLACE FUNCTION public.lumen_lock_mobile_upload(device uuid,csrf_value text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.lumen_lock_mobile(device,CASE WHEN EXISTS(SELECT 1 FROM public.devices d
  WHERE d.id=device AND d.user_id=public.lumen_uid() AND 'drive'=ANY(d.capabilities)) THEN 'drive' ELSE 'chat' END);
 PERFORM 1 FROM public.devices d JOIN public.sessions s ON s.device_id=d.id
 WHERE d.id=device AND d.user_id=public.lumen_uid() AND s.user_id=public.lumen_uid()
  AND s.csrf=csrf_value AND s.expires>clock_timestamp() FOR SHARE OF d,s;
 IF NOT FOUND THEN
  RAISE EXCEPTION 'Mobile upload session or device grant changed' USING ERRCODE='42501';
 END IF;
END $$;

CREATE OR REPLACE FUNCTION public.lumen_drive_migration_upload(key uuid, device uuid)
RETURNS TABLE(data_owner lumen_data_owner,metadata jsonb,received bigint)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT t.data_owner,t.metadata,t.received FROM public.drive_uploads t
 JOIN public.devices d ON d.id=t.device_id JOIN public.users u ON u.id=d.user_id
 WHERE t.id=key AND t.user_id=public.lumen_uid() AND t.device_id=device
 AND d.user_id=public.lumen_uid() AND d.kind='desktop' AND NOT d.revoked
 AND u.active AND d.capabilities && ARRAY['drive','chat'] FOR SHARE OF d,u
$$;
