-- Forward-only authority-row acquisition; source/domain locks in SQL126 are unchanged.
CREATE OR REPLACE FUNCTION lumen_lock_task_result_reader(expected_origin text, reader_kind text,
 reader_device uuid, reader_csrf text, reader_area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 expiry timestamptz;
BEGIN
 IF reader_area NOT IN ('tasks','artifacts') OR reader_area IS NULL THEN
  RAISE EXCEPTION 'unsupported result channel' USING ERRCODE='42501';
 END IF;
 -- Prehold every authority row without waiting; the original validators remain authoritative.
 IF (reader_kind IN ('compose','mobile') AND reader_device IS NOT NULL AND reader_csrf IS NOT NULL AND reader_csrf<>''
 OR reader_kind='native' AND reader_device IS NOT NULL AND reader_csrf IS NULL
 OR reader_kind='browser' AND reader_device IS NULL AND reader_csrf IS NOT NULL AND reader_csrf<>''
 OR reader_kind='legacy' AND reader_device IS NULL AND reader_csrf IS NULL) IS NOT TRUE THEN
  RAISE EXCEPTION 'incomplete result reader' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM users WHERE id=lumen_uid() FOR SHARE NOWAIT;
 IF NOT FOUND THEN RAISE EXCEPTION 'account unavailable' USING ERRCODE='42501'; END IF;
 IF reader_device IS NOT NULL THEN
  PERFORM 1 FROM devices WHERE id=reader_device AND user_id=lumen_uid() FOR SHARE NOWAIT;
  IF NOT FOUND THEN RAISE EXCEPTION 'reader device unavailable' USING ERRCODE='42501'; END IF;
 END IF;
 IF reader_kind IN ('compose','mobile','browser') THEN
  PERFORM 1 FROM sessions WHERE user_id=lumen_uid() AND device_id IS NOT DISTINCT FROM reader_device
  AND csrf=reader_csrf FOR SHARE NOWAIT;
  IF NOT FOUND THEN RAISE EXCEPTION 'current session revoked' USING ERRCODE='42501'; END IF;
 END IF;
 IF reader_kind='compose' THEN
  PERFORM 1 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
  WHERE a.user_id=lumen_uid() AND a.device_id=reader_device
  AND s.user_id=lumen_uid() AND s.device_id=reader_device AND s.csrf=reader_csrf
  FOR SHARE OF a,s NOWAIT;
  IF NOT FOUND THEN RAISE EXCEPTION 'app session unavailable' USING ERRCODE='42501'; END IF;
 END IF;
 IF reader_kind='compose' THEN
  IF reader_device IS NULL OR reader_csrf IS NULL OR reader_csrf='' THEN
   RAISE EXCEPTION 'incomplete app reader' USING ERRCODE='42501';
  END IF;
  PERFORM lumen_lock_desktop_session(reader_device,reader_csrf,expected_origin,'translate');
 ELSIF reader_kind='native' THEN
  IF reader_device IS NULL OR reader_csrf IS NOT NULL THEN
   RAISE EXCEPTION 'incomplete native reader' USING ERRCODE='42501';
  END IF;
  IF reader_area='tasks' THEN
   PERFORM lumen_lock_desktop_device(reader_device,reader_area);
  ELSE
   -- The existing artifact transport has its own read grant, not a tasks grant.
   PERFORM 1 FROM devices d JOIN users u ON u.id=d.user_id
   WHERE d.id=reader_device AND d.user_id=lumen_uid() AND d.kind='desktop'
   AND NOT d.revoked AND u.active AND 'artifacts'=ANY(d.capabilities) FOR SHARE OF d,u;
   IF NOT FOUND THEN RAISE EXCEPTION 'artifact permission revoked' USING ERRCODE='42501'; END IF;
  END IF;
 ELSIF reader_kind='mobile' THEN
  IF reader_device IS NULL OR reader_csrf IS NULL OR reader_csrf='' THEN
   RAISE EXCEPTION 'incomplete mobile reader' USING ERRCODE='42501';
  END IF;
  PERFORM lumen_lock_mobile(reader_device,reader_area);
  SELECT s.expires INTO expiry FROM sessions s
  WHERE s.user_id=lumen_uid() AND s.device_id=reader_device AND s.csrf=reader_csrf FOR SHARE;
  IF NOT FOUND OR expiry<=clock_timestamp() THEN
   RAISE EXCEPTION 'current mobile session revoked' USING ERRCODE='42501';
  END IF;
 ELSIF reader_kind='browser' THEN
  IF reader_device IS NOT NULL OR reader_csrf IS NULL OR reader_csrf='' THEN
   RAISE EXCEPTION 'incomplete browser reader' USING ERRCODE='42501';
  END IF;
  SELECT s.expires INTO expiry FROM sessions s JOIN users u ON u.id=s.user_id
  WHERE s.user_id=lumen_uid() AND s.device_id IS NULL AND s.csrf=reader_csrf AND u.active
  FOR SHARE OF u,s;
  IF NOT FOUND OR expiry<=clock_timestamp() THEN
   RAISE EXCEPTION 'current browser session revoked' USING ERRCODE='42501';
  END IF;
 ELSIF reader_kind='legacy' AND reader_device IS NULL AND reader_csrf IS NULL THEN
  PERFORM 1 FROM users WHERE id=lumen_uid() AND active FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'account unavailable' USING ERRCODE='42501'; END IF;
 ELSE
  RAISE EXCEPTION 'incomplete result reader' USING ERRCODE='42501';
 END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_task_result_reader(text,text,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_task_result_reader(text,text,uuid,text,text) TO lumen_app;
