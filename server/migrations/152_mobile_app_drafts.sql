-- App changes are pure, exact-source proposals under the existing Code/device proof.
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
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%' AND job.idempotency_key NOT LIKE 'tool-test:%' AND job.idempotency_key NOT LIKE 'app-change:%') THEN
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
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%' AND job.idempotency_key NOT LIKE 'tool-test:%' AND job.idempotency_key NOT LIKE 'app-change:%') THEN
  RAISE EXCEPTION 'code plan must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO code_plan_tasks VALUES(identity,lumen_uid(),device,actual_revision,lumen_desktop_text_contract(job));
 RETURN lumen_lock_code_plan_task(identity);
END $$;


-- The shared insert marker is provenance, not a Desktop login. Mobile Code
-- producers are classified before their immutable tool/plan binding is created.
CREATE OR REPLACE FUNCTION lumen_record_desktop_task_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF EXISTS(SELECT 1 FROM devices WHERE id=NEW.tool_device_id AND user_id=NEW.actor_id
  AND (kind='desktop' OR (kind='mobile' AND NEW.idempotency_key LIKE ANY(
   ARRAY['code:%','code-plan:%','tool-test:%','block-proposal:%','app-change:%'])))) THEN
  INSERT INTO desktop_app_task_inserts(task_id,created_xact) VALUES(NEW.id,pg_current_xact_id());
 END IF;
 RETURN NEW;
END $$;
