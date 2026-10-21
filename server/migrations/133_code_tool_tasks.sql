-- Tool examples retain the same pure, private Code-task proof as goal/flow proposals.
CREATE OR REPLACE FUNCTION lumen_lock_code_plan_task(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof code_plan_tasks; job tasks;
BEGIN
 SELECT * INTO proof FROM code_plan_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code plan not owned' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%' AND job.idempotency_key NOT LIKE 'tool-test:%') THEN
  RAISE EXCEPTION 'code plan contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code plan destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid()
 AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code plan destination revoked' USING ERRCODE='42501'; END IF;
 RETURN true;
END $$;

CREATE OR REPLACE FUNCTION lumen_bind_code_plan_task(identity uuid,device uuid,expected_revision integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; proof code_plan_tasks; actual_revision integer; inserted_xact xid8;
BEGIN
 actual_revision:=lumen_lock_code_workflow_device(device,expected_revision);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device THEN
  RAISE EXCEPTION 'code plan not owned' USING ERRCODE='42501';
 END IF;
 SELECT * INTO proof FROM code_plan_tasks WHERE task_id=identity FOR SHARE;
 IF FOUND THEN
  IF proof.device_id IS DISTINCT FROM device OR proof.permissions_revision IS DISTINCT FROM actual_revision THEN
   RAISE EXCEPTION 'code plan origin changed' USING ERRCODE='42501';
  END IF;
  RETURN lumen_lock_code_plan_task(identity);
 END IF;
 SELECT created_xact INTO inserted_xact FROM desktop_app_task_inserts WHERE task_id=identity FOR SHARE;
 IF NOT FOUND OR inserted_xact IS DISTINCT FROM pg_current_xact_id() OR job.state<>'queued' OR job.generation<>1
 OR lumen_desktop_text_contract(job) IS NULL
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%' AND job.idempotency_key NOT LIKE 'tool-test:%') THEN
  RAISE EXCEPTION 'code plan must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO code_plan_tasks VALUES(identity,lumen_uid(),device,actual_revision,lumen_desktop_text_contract(job));
 RETURN lumen_lock_code_plan_task(identity);
END $$;

-- Saved tools delegate a normal assistant job; pure proposals remain separate.
-- Keep provenance after device/entry removal so a missing origin cannot become
-- an ordinary unbound job. Only deleting the task removes its private proof.
CREATE TABLE code_tool_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL,
 device_id uuid NOT NULL,
 permissions_revision integer NOT NULL CHECK(permissions_revision>0),
 entry_id uuid NOT NULL,
 entry_revision integer NOT NULL CHECK(entry_revision>0),
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32)
);
REVOKE ALL ON code_tool_tasks FROM PUBLIC,lumen_app;
CREATE TRIGGER code_tool_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind='assistant' AND NEW.target='server' AND NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL
 AND NEW.idempotency_key LIKE 'code:%') EXECUTE FUNCTION lumen_record_desktop_task_insert();

CREATE FUNCTION lumen_code_tool_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server'
 AND (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,(job).workspace_id,
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,
  (job).context_ids,(job).attachments,(job).speech_language)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_code_tool_contract(tasks) FROM PUBLIC;

CREATE FUNCTION lumen_lock_code_tool_task(identity uuid,hold_task boolean DEFAULT true) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof code_tool_tasks; job tasks;
BEGIN
 SELECT * INTO proof FROM code_tool_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code tool not owned' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
 PERFORM 1 FROM code_library WHERE id=proof.entry_id AND owner_id=lumen_uid()
 AND kind='tool' AND NOT archived AND revision=proof.entry_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code tool changed' USING ERRCODE='42501'; END IF;
 IF hold_task THEN
  SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 ELSE
  -- A normal target tool can update its own task on another actor connection.
  -- Device and entry rows stay locked throughout that actual invocation.
  SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid();
 END IF;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_tool_contract(job) IS DISTINCT FROM proof.contract_hash
 OR job.idempotency_key NOT LIKE 'code:'||proof.entry_id::text||':%' THEN
  RAISE EXCEPTION 'code tool contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code tool destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid()
 AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code tool destination revoked' USING ERRCODE='42501'; END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_tool_task(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_tool_task(uuid,boolean) TO lumen_app;

CREATE FUNCTION lumen_bind_code_tool_task(identity uuid,device uuid,expected_revision integer,entry uuid,expected_entry_revision integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; proof code_tool_tasks; actual_revision integer; inserted_xact xid8;
BEGIN
 IF expected_revision IS NULL OR expected_revision<1 THEN
  RAISE EXCEPTION 'code tool requires original revision' USING ERRCODE='42501';
 END IF;
 actual_revision:=lumen_lock_code_workflow_device(device,expected_revision);
 PERFORM 1 FROM code_library WHERE id=entry AND owner_id=lumen_uid()
 AND kind='tool' AND NOT archived AND revision=expected_entry_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code tool changed' USING ERRCODE='42501'; END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device THEN
  RAISE EXCEPTION 'code tool not owned' USING ERRCODE='42501';
 END IF;
 SELECT * INTO proof FROM code_tool_tasks WHERE task_id=identity FOR SHARE;
 IF FOUND THEN
  IF proof.device_id IS DISTINCT FROM device OR proof.permissions_revision IS DISTINCT FROM actual_revision
  OR proof.entry_id IS DISTINCT FROM entry OR proof.entry_revision IS DISTINCT FROM expected_entry_revision THEN
   RAISE EXCEPTION 'code tool origin changed' USING ERRCODE='42501';
  END IF;
  RETURN lumen_lock_code_tool_task(identity);
 END IF;
 SELECT created_xact INTO inserted_xact FROM desktop_app_task_inserts WHERE task_id=identity FOR SHARE;
 IF NOT FOUND OR inserted_xact IS DISTINCT FROM pg_current_xact_id() OR job.state<>'queued' OR job.generation<>1
 OR lumen_code_tool_contract(job) IS NULL OR job.idempotency_key NOT LIKE 'code:'||entry::text||':%' THEN
  RAISE EXCEPTION 'code tool must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO code_tool_tasks VALUES(identity,lumen_uid(),device,actual_revision,entry,expected_entry_revision,lumen_code_tool_contract(job));
 RETURN lumen_lock_code_tool_task(identity);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_code_tool_task(uuid,uuid,integer,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_code_tool_task(uuid,uuid,integer,uuid,integer) TO lumen_app;
