CREATE FUNCTION lumen_lock_desktop_device(device uuid, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 PERFORM 1 FROM devices d JOIN users u ON u.id=d.user_id
 WHERE d.id=device AND d.user_id=lumen_uid() AND d.kind='desktop'
 AND NOT d.revoked AND u.active AND 'tasks'=ANY(d.capabilities)
 AND area=ANY(d.capabilities) FOR SHARE OF d,u;
 IF NOT FOUND THEN RAISE EXCEPTION 'desktop tool permission revoked' USING ERRCODE='42501'; END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_desktop_device(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_desktop_device(uuid,text) TO lumen_app;
