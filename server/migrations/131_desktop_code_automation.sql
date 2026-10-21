-- Durable automation delegates to the paired device, never an expired UI cookie.
ALTER TABLE code_block_triggers ADD COLUMN device_revision integer
 CHECK(device_revision IS NULL OR (device_revision>0 AND device_id IS NOT NULL));
ALTER TABLE code_block_triggers ADD COLUMN desktop_bound boolean NOT NULL DEFAULT false;
ALTER TABLE code_block_triggers ADD CONSTRAINT code_block_trigger_desktop_binding
 CHECK(NOT desktop_bound OR (device_id IS NOT NULL AND device_revision IS NOT NULL));

CREATE FUNCTION lumen_lock_code_workflow_device(device uuid, expected_revision integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE actual_revision integer;
BEGIN
 PERFORM lumen_lock_desktop_device(device,'code');
 SELECT permissions_revision INTO actual_revision FROM devices
 WHERE id=device AND user_id=lumen_uid() AND kind='desktop' AND NOT revoked FOR SHARE;
 IF NOT FOUND OR (expected_revision IS NOT NULL AND actual_revision<>expected_revision) THEN
  RAISE EXCEPTION 'code workflow permission revoked' USING ERRCODE='42501';
 END IF;
 RETURN actual_revision;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_workflow_device(uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_workflow_device(uuid,integer) TO lumen_app;

CREATE TABLE code_plan_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL,
 device_id uuid NOT NULL,
 permissions_revision integer NOT NULL CHECK(permissions_revision>0),
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32)
);
REVOKE ALL ON code_plan_tasks FROM PUBLIC,lumen_app;

CREATE FUNCTION lumen_lock_code_plan_task(identity uuid) RETURNS boolean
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
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%') THEN
  RAISE EXCEPTION 'code plan contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code plan destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid()
 AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code plan destination revoked' USING ERRCODE='42501'; END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_plan_task(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_plan_task(uuid) TO lumen_app;

CREATE FUNCTION lumen_bind_code_plan_task(identity uuid,device uuid,expected_revision integer)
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
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%') THEN
  RAISE EXCEPTION 'code plan must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO code_plan_tasks VALUES(identity,lumen_uid(),device,actual_revision,lumen_desktop_text_contract(job));
 RETURN lumen_lock_code_plan_task(identity);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_code_plan_task(uuid,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_code_plan_task(uuid,uuid,integer) TO lumen_app;

CREATE FUNCTION lumen_code_plan_task_readable(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof code_plan_tasks; job tasks;
BEGIN
 SELECT * INTO proof FROM code_plan_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 RETURN coalesce(FOUND AND proof.user_id=lumen_uid() AND job.tool_device_id=proof.device_id
 AND lumen_desktop_text_contract(job)=proof.contract_hash,false);
END $$;
REVOKE ALL ON FUNCTION lumen_code_plan_task_readable(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_code_plan_task_readable(uuid) TO lumen_app;
