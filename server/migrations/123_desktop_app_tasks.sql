CREATE TABLE desktop_app_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL,
 device_id uuid NOT NULL,
 app text NOT NULL CHECK(app='compose'),
 origin text NOT NULL,
 session_hash text NOT NULL,
 permissions_revision integer NOT NULL,
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32),
 created timestamptz NOT NULL DEFAULT now()
);
-- Session/login removal must revoke authority without erasing task provenance.
REVOKE ALL ON desktop_app_tasks FROM PUBLIC,lumen_app;

CREATE TABLE desktop_app_task_inserts (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 created_xact xid8 NOT NULL
);
REVOKE ALL ON desktop_app_task_inserts FROM PUBLIC,lumen_app;

CREATE FUNCTION lumen_record_desktop_task_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF EXISTS(SELECT 1 FROM devices WHERE id=NEW.tool_device_id AND user_id=NEW.actor_id AND kind='desktop') THEN
  INSERT INTO desktop_app_task_inserts(task_id,created_xact) VALUES(NEW.id,pg_current_xact_id());
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_record_desktop_task_insert() FROM PUBLIC;
CREATE TRIGGER desktop_app_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind='text_transform' AND NEW.target='server' AND NOT NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL)
EXECUTE FUNCTION lumen_record_desktop_task_insert();

CREATE FUNCTION lumen_desktop_text_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='text_transform' AND (job).target='server'
 AND NOT (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,(job).workspace_id,
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,(job).speech_language)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_desktop_text_contract(tasks) FROM PUBLIC;

CREATE FUNCTION lumen_lock_desktop_task(identity uuid, expected_origin text,
 request_access boolean, request_device uuid, request_csrf text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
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
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,'translate');
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'app task contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM desktop_app_tasks WHERE task_id=identity AND session_hash=proof.session_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task binding revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM desktop_app_logins WHERE session_hash=proof.session_hash
 AND user_id=proof.user_id AND device_id=proof.device_id AND app=proof.app AND consumed
 AND origin=proof.origin AND permissions_revision=proof.permissions_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task origin revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task destination revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid()
 AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task destination revoked' USING ERRCODE='42501'; END IF;
 -- Waiting for the task or destination row must not retain an expired cookie.
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,'translate');
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_desktop_task(uuid,text,boolean,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_desktop_task(uuid,text,boolean,uuid,text) TO lumen_app;

CREATE FUNCTION lumen_bind_desktop_task(identity uuid, device_value uuid, csrf_value text, expected_origin text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 job tasks;
 session_value text;
 revision_value integer;
 inserted_xact xid8;
BEGIN
 PERFORM lumen_lock_desktop_session(device_value,csrf_value,expected_origin,'translate');
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device_value THEN
  RAISE EXCEPTION 'app task not owned' USING ERRCODE='42501';
 END IF;
 IF EXISTS(SELECT 1 FROM desktop_app_tasks WHERE task_id=identity) THEN
  RETURN lumen_lock_desktop_task(identity,expected_origin,true,device_value,csrf_value);
 END IF;
 SELECT created_xact INTO inserted_xact FROM desktop_app_task_inserts WHERE task_id=identity FOR SHARE;
 IF NOT FOUND OR inserted_xact IS DISTINCT FROM pg_current_xact_id()
 OR job.state<>'queued' OR job.generation<>1 OR lumen_desktop_text_contract(job) IS NULL THEN
  RAISE EXCEPTION 'app task must be created atomically' USING ERRCODE='42501';
 END IF;
 SELECT a.session_hash,a.permissions_revision INTO session_value,revision_value
 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
 WHERE a.device_id=device_value AND a.user_id=lumen_uid() AND a.app='compose'
 AND a.origin=expected_origin AND a.consumed AND s.csrf=csrf_value;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task session revoked' USING ERRCODE='42501'; END IF;
 INSERT INTO desktop_app_tasks(task_id,user_id,device_id,app,origin,session_hash,permissions_revision,contract_hash)
 VALUES(identity,lumen_uid(),device_value,'compose',expected_origin,session_value,revision_value,lumen_desktop_text_contract(job));
 RETURN lumen_lock_desktop_task(identity,expected_origin,true,device_value,csrf_value);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_desktop_task(uuid,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_desktop_task(uuid,uuid,text,text) TO lumen_app;
