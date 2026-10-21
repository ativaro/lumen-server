-- Current readers do not borrow the producing session or its execution authority.
CREATE FUNCTION lumen_lock_task_result_reader(expected_origin text, reader_kind text,
 reader_device uuid, reader_csrf text, reader_area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 expiry timestamptz;
BEGIN
 IF reader_area NOT IN ('tasks','artifacts') OR reader_area IS NULL THEN
  RAISE EXCEPTION 'unsupported result channel' USING ERRCODE='42501';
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

CREATE FUNCTION lumen_lock_desktop_task_result(identity uuid, expected_origin text,
 reader_kind text, reader_device uuid, reader_csrf text, reader_area text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 proof desktop_app_tasks;
 current_proof desktop_app_tasks;
 known_bound boolean;
 job tasks;
BEGIN
 SELECT * INTO proof FROM desktop_app_tasks WHERE task_id=identity;
 known_bound := FOUND;
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 IF known_bound AND (reader_kind='legacy' OR proof.user_id IS DISTINCT FROM lumen_uid()
 OR proof.app IS DISTINCT FROM 'compose' OR proof.origin IS DISTINCT FROM expected_origin) THEN
  RAISE EXCEPTION 'result provenance unavailable' USING ERRCODE='42501';
 END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND lumen_role(workspace_id) IS NOT NULL FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'result unavailable' USING ERRCODE='42501'; END IF;
 SELECT * INTO current_proof FROM desktop_app_tasks WHERE task_id=identity FOR SHARE;
 IF FOUND IS DISTINCT FROM known_bound OR current_proof IS DISTINCT FROM proof THEN
  -- Never acquire a new reader/session authority after taking the task lock.
  RAISE EXCEPTION 'result classification changed; retry' USING ERRCODE='42501';
 END IF;
 IF reader_kind='compose' AND (job.actor_id IS DISTINCT FROM lumen_uid()
 OR job.kind<>'text_transform' OR job.target<>'server' OR job.tools_enabled
 OR job.parent_id IS NOT NULL OR job.conversation_id IS DISTINCT FROM job.id
 OR job.context_ids IS DISTINCT FROM '[]'::jsonb OR job.attachments IS DISTINCT FROM '[]'::jsonb
 OR job.service_refs IS DISTINCT FROM '[]'::jsonb OR job.history_snapshot IS DISTINCT FROM '[]'::jsonb
 OR job.routine_id IS NOT NULL OR job.media_file IS NOT NULL OR job.photo_import_id IS NOT NULL
 OR job.photo_recipe IS NOT NULL OR job.model IS NOT NULL OR job.persona_choice IS DISTINCT FROM '') THEN
  RAISE EXCEPTION 'result outside Compose scope' USING ERRCODE='42501';
 END IF;
 IF known_bound THEN
  IF job.actor_id IS DISTINCT FROM proof.user_id OR job.tool_device_id IS DISTINCT FROM proof.device_id
  OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash THEN
   RAISE EXCEPTION 'result contract changed' USING ERRCODE='42501';
  END IF;
 END IF;
 IF known_bound OR reader_kind='compose' THEN
  PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'result storage unavailable' USING ERRCODE='42501'; END IF;
 END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid() FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'result access revoked' USING ERRCODE='42501'; END IF;
 -- Exact current reader expiry is checked after task/proof/storage waits.
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 RETURN known_bound;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_desktop_task_result(uuid,text,text,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_desktop_task_result(uuid,text,text,uuid,text,text) TO lumen_app;
