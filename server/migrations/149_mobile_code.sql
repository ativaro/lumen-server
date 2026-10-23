-- Code uses the actual paired-device kind; no mobile session becomes a Desktop session.
CREATE FUNCTION lumen_lock_code_area(device uuid, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE kind text;
BEGIN
 SELECT d.kind INTO kind FROM devices d WHERE d.id=device AND d.user_id=lumen_uid() FOR SHARE;
 IF kind='mobile' THEN
  PERFORM lumen_lock_mobile(device,CASE WHEN area='memory' THEN 'notes' ELSE area END);
 ELSIF kind='desktop' THEN
  PERFORM lumen_lock_desktop_device(device,CASE WHEN area='memory_sync' THEN 'memory' ELSE area END);
 ELSE RAISE EXCEPTION 'code device unavailable' USING ERRCODE='42501';
 END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_area(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_area(uuid,text) TO lumen_app;

CREATE OR REPLACE FUNCTION lumen_lock_code_workflow_device(device uuid, expected_revision integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE actual_revision integer;
BEGIN
 PERFORM lumen_lock_code_area(device,'code');
 PERFORM lumen_lock_code_area(device,'tasks');
 SELECT permissions_revision INTO actual_revision FROM devices
 WHERE id=device AND user_id=lumen_uid() AND kind IN ('desktop','mobile') AND NOT revoked FOR SHARE;
 IF NOT FOUND OR (expected_revision IS NOT NULL AND actual_revision<>expected_revision) THEN
  RAISE EXCEPTION 'code workflow permission revoked' USING ERRCODE='42501';
 END IF;
 RETURN actual_revision;
END $$;

CREATE OR REPLACE FUNCTION lumen_lock_code_project_origin(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof code_project_origins; run code_project_runs; job tasks; entry code_library;
BEGIN
 SELECT * INTO proof FROM code_project_origins WHERE run_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.owner_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code project not owned' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM users WHERE id=proof.owner_id AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code account unavailable' USING ERRCODE='42501'; END IF;
 IF proof.device_id IS NOT NULL THEN
  PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
  PERFORM lumen_lock_code_area(proof.device_id,'tasks');
  PERFORM lumen_lock_code_area(proof.device_id,'artifacts');
 END IF;
 SELECT * INTO run FROM code_project_runs WHERE id=identity;
 SELECT * INTO entry FROM code_library WHERE id=run.entry_id AND NOT archived FOR UPDATE;
 SELECT * INTO job FROM tasks WHERE id=run.task_id FOR SHARE;
 -- The task/file readers can already be waiting behind a run deletion. Do not
 -- invert that order by pinning the run; re-read its immutable contract last.
 SELECT * INTO run FROM code_project_runs WHERE id=identity;
 IF entry.id IS NULL OR job.id IS NULL OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_project_contract(run,job,entry) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'code project origin changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=proof.owner_id AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=proof.owner_id
 AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code destination revoked' USING ERRCODE='42501'; END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_project_origin(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_project_origin(uuid) TO lumen_app;

CREATE OR REPLACE FUNCTION lumen_bind_code_project_origin(identity uuid,device uuid,revision integer,csrf text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE run code_project_runs; job tasks; entry code_library; contract bytea;
BEGIN
 SELECT * INTO run FROM code_project_runs WHERE id=identity AND owner_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code project not owned' USING ERRCODE='42501'; END IF;
 IF EXISTS(SELECT 1 FROM code_project_origins WHERE run_id=identity) THEN
  RAISE EXCEPTION 'code project already bound' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM code_project_run_inserts WHERE run_id=identity AND created_xact=pg_current_xact_id() FOR SHARE;
 IF NOT FOUND OR run.state<>'queued' OR run.generation<>1 THEN
  RAISE EXCEPTION 'code project requires atomic creation' USING ERRCODE='42501';
 END IF;
 IF device IS NULL THEN
  IF revision IS NOT NULL OR csrf IS NULL OR NOT EXISTS(
    SELECT 1 FROM sessions WHERE user_id=lumen_uid() AND sessions.csrf=lumen_bind_code_project_origin.csrf
     AND device_id IS NULL AND expires>clock_timestamp() FOR SHARE) THEN
   RAISE EXCEPTION 'code project requires current browser authority' USING ERRCODE='42501';
  END IF;
 ELSE
  IF revision IS NULL OR revision<1 THEN
   RAISE EXCEPTION 'code project requires original revision' USING ERRCODE='42501';
  END IF;
  PERFORM lumen_lock_code_workflow_device(device,revision);
  PERFORM lumen_lock_code_area(device,'tasks');
  PERFORM lumen_lock_code_area(device,'artifacts');
 END IF;
 SELECT * INTO job FROM tasks WHERE id=run.task_id AND state='queued' AND generation=1 FOR UPDATE;
 SELECT * INTO entry FROM code_library WHERE id=run.entry_id AND NOT archived FOR SHARE;
 contract:=lumen_code_project_contract(run,job,entry);
 IF contract IS NULL OR job.tool_device_id IS DISTINCT FROM device THEN
  RAISE EXCEPTION 'invalid code project contract' USING ERRCODE='42501';
 END IF;
 INSERT INTO code_project_origins VALUES(identity,run.task_id,lumen_uid(),device,revision,contract);
 RETURN lumen_lock_code_project_origin(identity);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_code_project_origin(uuid,uuid,integer,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_code_project_origin(uuid,uuid,integer,text) TO lumen_app;


-- A manual editor candidate is immutable and covered by the same private run proof.
ALTER TABLE code_project_runs ADD COLUMN manual_snapshot jsonb;
CREATE OR REPLACE FUNCTION lumen_code_project_contract(run code_project_runs,job tasks,entry code_library)
RETURNS bytea LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server'
 AND (job).actor_id=(run).owner_id
 AND (entry).owner_id=(run).owner_id
 AND (entry).kind='code' AND (entry).revision=(run).entry_revision
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).idempotency_key='coding:'||(run).id::text
 THEN sha256(convert_to(jsonb_build_array((run).id,(run).entry_id,(run).owner_id,
  (run).task_id,(run).generation,(run).entry_revision,(run).repo_revision,
  (run).idempotency_key,(run).request_hash,(run).base_snapshot,(entry).project_id,
  (job).workspace_id,(job).prompt,(job).request_hash,(job).tool_device_id,(job).tools_enabled)::text || CASE WHEN (run).manual_snapshot IS NULL THEN '' ELSE (run).manual_snapshot::text END,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_code_project_contract(code_project_runs,tasks,code_library) FROM PUBLIC;


-- The shared insert marker is provenance, not a Desktop login. Mobile Code
-- producers are classified before their immutable tool/plan binding is created.
CREATE OR REPLACE FUNCTION lumen_record_desktop_task_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF EXISTS(SELECT 1 FROM devices WHERE id=NEW.tool_device_id AND user_id=NEW.actor_id
  AND (kind='desktop' OR (kind='mobile' AND NEW.idempotency_key LIKE ANY(
   ARRAY['code:%','code-plan:%','tool-test:%','block-proposal:%'])))) THEN
  INSERT INTO desktop_app_task_inserts(task_id,created_xact) VALUES(NEW.id,pg_current_xact_id());
 END IF;
 RETURN NEW;
END $$;
