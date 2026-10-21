ALTER TABLE desktop_app_logins DROP CONSTRAINT desktop_app_logins_app_check;
ALTER TABLE desktop_app_logins ADD CHECK(app IN ('notes','projects','code','compose','audio','vault','inbox'));

CREATE OR REPLACE FUNCTION lumen_lock_desktop_session(device uuid, csrf_value text, expected_origin text, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 grant_revision integer;
 session_expiry timestamptz;
BEGIN
 SELECT d.permissions_revision INTO grant_revision
 FROM devices d JOIN users u ON u.id=d.user_id
 WHERE d.id=device AND d.user_id=lumen_uid() AND d.kind='desktop'
 AND NOT d.revoked AND u.active AND area IN ('notes','projects','code','translate','media','vault_sync','inbox')
 AND area=ANY(d.capabilities) FOR SHARE OF d,u;
 IF NOT FOUND THEN RAISE EXCEPTION 'desktop permission revoked' USING ERRCODE='42501'; END IF;

 SELECT s.expires INTO session_expiry
 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
 WHERE a.device_id=device AND a.user_id=lumen_uid() AND a.consumed
 AND a.origin=expected_origin AND a.permissions_revision=grant_revision
 AND CASE a.app WHEN 'compose' THEN 'translate' WHEN 'audio' THEN 'media' WHEN 'vault' THEN 'vault_sync' ELSE a.app END=area
 AND s.user_id=a.user_id AND s.device_id=device AND s.csrf=csrf_value
 FOR SHARE OF a,s;
 IF NOT FOUND OR session_expiry<=clock_timestamp() THEN
  RAISE EXCEPTION 'desktop session expired or revoked' USING ERRCODE='42501';
 END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_desktop_session(uuid,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_desktop_session(uuid,text,text,text) TO lumen_app;

