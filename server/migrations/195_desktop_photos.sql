-- Add Photos to paired app sessions. Existing grants and photo data stay unchanged.
ALTER TABLE desktop_app_logins DROP CONSTRAINT desktop_app_logins_app_check;
ALTER TABLE desktop_app_logins ADD CHECK(app IN ('notes','projects','code','compose','audio','vault','inbox','photos'));

CREATE OR REPLACE FUNCTION lumen_lock_desktop_session(device uuid, csrf_value text, expected_origin text, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 grant_revision integer;
 session_expiry timestamptz;
BEGIN
 SELECT d.permissions_revision INTO grant_revision
 FROM devices d JOIN users u ON u.id=d.user_id
 WHERE d.id=device AND d.user_id=lumen_uid() AND d.kind='desktop'
 AND NOT d.revoked AND u.active AND area IN ('notes','projects','code','translate','media','vault_sync','inbox','photos')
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

ALTER TABLE desktop_app_tasks DROP CONSTRAINT desktop_app_tasks_app_check;
ALTER TABLE desktop_app_tasks ADD CHECK(app IN ('compose','photos'));
DROP TRIGGER desktop_app_task_insert_provenance ON tasks;
CREATE TRIGGER desktop_app_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind IN ('text_transform','photo_process','photo_ocr','photo_analyze','photo_edit','photo_import')
 AND NEW.target='server' AND NOT NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL)
EXECUTE FUNCTION lumen_record_desktop_task_insert();

CREATE FUNCTION lumen_desktop_photo_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind IN ('photo_process','photo_ocr','photo_analyze','photo_edit','photo_import')
 AND (job).target='server' AND NOT (job).tools_enabled AND NOT (job).photo_background
 AND (job).tool_device_id IS NOT NULL AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND CASE WHEN (job).kind='photo_import' THEN (job).photo_import_id IS NOT NULL AND (job).media_file IS NULL
 ELSE (job).media_file IS NOT NULL AND (job).photo_import_id IS NULL END
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),
 (job).tool_device_id,(job).kind,(job).prompt,(job).request_hash,(job).idempotency_key,
 (job).speech_language,(job).media_file,(job).photo_import_id,(job).photo_recipe)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_desktop_photo_contract(tasks) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.lumen_lock_desktop_task(identity uuid, expected_origin text, request_access boolean, request_device uuid, request_csrf text)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
 proof desktop_app_tasks;
 job tasks;
 live_csrf text;
BEGIN
 SELECT * INTO proof FROM desktop_app_tasks WHERE task_id=identity;
 IF NOT FOUND THEN
  IF request_access AND (request_device IS NOT NULL OR request_csrf IS NOT NULL) THEN
   RAISE EXCEPTION 'app task not bound' USING ERRCODE='42501';
  END IF;
  RETURN false;
 END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() OR proof.origin IS DISTINCT FROM expected_origin
 OR (request_access AND (request_device IS DISTINCT FROM proof.device_id OR request_csrf IS NULL)) THEN
  RAISE EXCEPTION 'app task permission revoked' USING ERRCODE='42501';
 END IF;
 SELECT csrf INTO live_csrf FROM sessions WHERE token_hash=proof.session_hash
 AND user_id=proof.user_id AND device_id=proof.device_id;
 IF NOT FOUND OR (request_access AND request_csrf IS DISTINCT FROM live_csrf) THEN
  RAISE EXCEPTION 'app task session revoked' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,CASE proof.app WHEN 'compose' THEN 'translate' ELSE 'photos' END);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR (CASE proof.app WHEN 'compose' THEN lumen_desktop_text_contract(job) ELSE lumen_desktop_photo_contract(job) END) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'app task contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM desktop_app_tasks WHERE task_id=identity AND session_hash=proof.session_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task binding revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM desktop_app_logins WHERE session_hash=proof.session_hash
 AND user_id=proof.user_id AND device_id=proof.device_id AND app=proof.app AND consumed
 AND origin=proof.origin AND permissions_revision=proof.permissions_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task origin revoked' USING ERRCODE='42501'; END IF;
 IF proof.app='compose' AND ((job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL) THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 -- Waiting for the task or destination row must not retain an expired cookie.
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,CASE proof.app WHEN 'compose' THEN 'translate' ELSE 'photos' END);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION lumen_bind_desktop_task(identity uuid, device_value uuid, csrf_value text, expected_origin text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 job tasks;
 session_value text;
 revision_value integer;
 inserted_xact xid8;
 app_value text;
 contract_value bytea;
BEGIN
 SELECT a.app INTO app_value FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
 WHERE a.device_id=device_value AND a.user_id=lumen_uid() AND a.app IN ('compose','photos')
 AND a.consumed AND a.origin=expected_origin AND s.csrf=csrf_value;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task session revoked' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_desktop_session(device_value,csrf_value,expected_origin,CASE app_value WHEN 'compose' THEN 'translate' ELSE 'photos' END);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device_value THEN
  RAISE EXCEPTION 'app task not owned' USING ERRCODE='42501';
 END IF;
 contract_value := CASE app_value WHEN 'compose' THEN lumen_desktop_text_contract(job) ELSE lumen_desktop_photo_contract(job) END;
 PERFORM lumen_lock_desktop_session(device_value,csrf_value,expected_origin,CASE app_value WHEN 'compose' THEN 'translate' ELSE 'photos' END);
 IF EXISTS(SELECT 1 FROM desktop_app_tasks WHERE task_id=identity) THEN
  RETURN lumen_lock_desktop_task(identity,expected_origin,true,device_value,csrf_value);
 END IF;
 SELECT created_xact INTO inserted_xact FROM desktop_app_task_inserts WHERE task_id=identity FOR SHARE;
 IF NOT FOUND OR inserted_xact IS DISTINCT FROM pg_current_xact_id()
 OR job.state<>'queued' OR job.generation<>1 OR contract_value IS NULL THEN
  RAISE EXCEPTION 'app task must be created atomically' USING ERRCODE='42501';
 END IF;
 SELECT a.session_hash,a.permissions_revision INTO session_value,revision_value
 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
 WHERE a.device_id=device_value AND a.user_id=lumen_uid() AND a.app=app_value
 AND a.origin=expected_origin AND a.consumed AND s.csrf=csrf_value;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task session revoked' USING ERRCODE='42501'; END IF;
 INSERT INTO desktop_app_tasks(task_id,user_id,device_id,app,origin,session_hash,permissions_revision,contract_hash)
 VALUES(identity,lumen_uid(),device_value,app_value,expected_origin,session_value,revision_value,contract_value);
 RETURN lumen_lock_desktop_task(identity,expected_origin,true,device_value,csrf_value);
END $$;

CREATE OR REPLACE FUNCTION public.lumen_lock_desktop_task_result(identity uuid, expected_origin text, reader_kind text, reader_device uuid, reader_csrf text, reader_area text)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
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
 OR proof.app NOT IN ('compose','photos') OR proof.origin IS DISTINCT FROM expected_origin) THEN
  RAISE EXCEPTION 'result provenance unavailable' USING ERRCODE='42501';
 END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND lumen_data_role(data_owner) IS NOT NULL FOR SHARE;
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
 IF reader_kind='photos' AND (job.actor_id IS DISTINCT FROM lumen_uid()
 OR job.kind NOT IN ('photo_process','photo_ocr','photo_analyze','photo_edit','photo_import')
 OR job.target<>'server' OR job.tools_enabled OR job.parent_id IS NOT NULL
 OR job.conversation_id IS DISTINCT FROM job.id OR job.context_ids IS DISTINCT FROM '[]'::jsonb
 OR job.attachments IS DISTINCT FROM '[]'::jsonb OR job.service_refs IS DISTINCT FROM '[]'::jsonb
 OR job.routine_id IS NOT NULL) THEN
  RAISE EXCEPTION 'result outside Photos scope' USING ERRCODE='42501';
 END IF;
 IF known_bound THEN
  IF job.actor_id IS DISTINCT FROM proof.user_id OR job.tool_device_id IS DISTINCT FROM proof.device_id
  OR (CASE proof.app WHEN 'compose' THEN lumen_desktop_text_contract(job) ELSE lumen_desktop_photo_contract(job) END) IS DISTINCT FROM proof.contract_hash THEN
   RAISE EXCEPTION 'result contract changed' USING ERRCODE='42501';
  END IF;
 END IF;
 IF known_bound AND proof.app='compose' OR reader_kind='compose' THEN
  IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,false);
 -- Exact current reader expiry is checked after task/proof/storage waits.
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 RETURN known_bound;
END $function$;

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
 IF (reader_kind IN ('compose','photos','mobile') AND reader_device IS NOT NULL AND reader_csrf IS NOT NULL AND reader_csrf<>''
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
 IF reader_kind IN ('compose','photos','mobile','browser') THEN
  PERFORM 1 FROM sessions WHERE user_id=lumen_uid() AND device_id IS NOT DISTINCT FROM reader_device
  AND csrf=reader_csrf FOR SHARE NOWAIT;
  IF NOT FOUND THEN RAISE EXCEPTION 'current session revoked' USING ERRCODE='42501'; END IF;
 END IF;
 IF reader_kind IN ('compose','photos') THEN
  PERFORM 1 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
  WHERE a.user_id=lumen_uid() AND a.device_id=reader_device
  AND s.user_id=lumen_uid() AND s.device_id=reader_device AND s.csrf=reader_csrf
  FOR SHARE OF a,s NOWAIT;
  IF NOT FOUND THEN RAISE EXCEPTION 'app session unavailable' USING ERRCODE='42501'; END IF;
 END IF;
 IF reader_kind IN ('compose','photos') THEN
  IF reader_device IS NULL OR reader_csrf IS NULL OR reader_csrf='' THEN
   RAISE EXCEPTION 'incomplete app reader' USING ERRCODE='42501';
  END IF;
  PERFORM lumen_lock_desktop_session(reader_device,reader_csrf,expected_origin,CASE reader_kind WHEN 'compose' THEN 'translate' ELSE 'photos' END);
  IF reader_kind='photos' THEN
   IF reader_area<>'tasks' THEN RAISE EXCEPTION 'Photos result outside tasks' USING ERRCODE='42501'; END IF;
   PERFORM lumen_lock_desktop_device(reader_device,'tasks');
  END IF;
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
