-- A Code run is delegated by its exact originating account/device authority.
CREATE TABLE code_project_run_inserts (
 run_id uuid PRIMARY KEY REFERENCES code_project_runs(id) ON DELETE CASCADE,
 created_xact xid8 NOT NULL
);
CREATE TABLE code_project_origins (
 run_id uuid PRIMARY KEY,
 task_id uuid NOT NULL UNIQUE REFERENCES tasks(id) ON DELETE CASCADE,
 owner_id uuid NOT NULL,
 device_id uuid,
 permissions_revision integer,
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32),
 CHECK((device_id IS NULL AND permissions_revision IS NULL)
    OR (device_id IS NOT NULL AND permissions_revision IS NOT NULL AND permissions_revision>0))
);
REVOKE ALL ON code_project_run_inserts,code_project_origins FROM PUBLIC,lumen_app;

CREATE FUNCTION lumen_record_code_project_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO code_project_run_inserts VALUES(NEW.id,pg_current_xact_id());
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_record_code_project_insert() FROM PUBLIC;
CREATE TRIGGER code_project_insert_origin AFTER INSERT ON code_project_runs
 FOR EACH ROW EXECUTE FUNCTION lumen_record_code_project_insert();

CREATE FUNCTION lumen_code_project_contract(run code_project_runs,job tasks,entry code_library)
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
  (job).workspace_id,(job).prompt,(job).request_hash,(job).tool_device_id,(job).tools_enabled)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_code_project_contract(code_project_runs,tasks,code_library) FROM PUBLIC;

CREATE FUNCTION lumen_lock_code_project_origin(identity uuid) RETURNS boolean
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
  PERFORM lumen_lock_desktop_device(proof.device_id,'tasks');
  PERFORM lumen_lock_desktop_device(proof.device_id,'artifacts');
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

CREATE FUNCTION lumen_bind_code_project_origin(identity uuid,device uuid,revision integer,csrf text)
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
  PERFORM lumen_lock_desktop_device(device,'tasks');
  PERFORM lumen_lock_desktop_device(device,'artifacts');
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

CREATE FUNCTION lumen_lock_code_project_task_origin(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE source uuid;
BEGIN
 SELECT run_id INTO source FROM code_project_origins WHERE task_id=identity;
 IF FOUND THEN RETURN lumen_lock_code_project_origin(source); END IF;
 IF EXISTS(SELECT 1 FROM code_project_runs WHERE task_id=identity AND owner_id=lumen_uid()) THEN
  RAISE EXCEPTION 'code project origin missing' USING ERRCODE='42501';
 END IF;
 RETURN false;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_project_task_origin(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_project_task_origin(uuid) TO lumen_app;

ALTER TABLE code_project_runs ADD COLUMN applied_revision integer CHECK(applied_revision>0);
ALTER TABLE code_project_runs ADD COLUMN applied_at timestamptz;
ALTER TABLE code_project_runs ADD CONSTRAINT code_project_applied_pair
 CHECK((applied_revision IS NULL)=(applied_at IS NULL));
GRANT UPDATE(applied_revision,applied_at) ON code_project_runs TO lumen_app;
