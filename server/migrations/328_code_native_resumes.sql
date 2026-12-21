-- Immutable receipts issued only by the worker clock. Keep the initial proof intact.
CREATE TABLE code_native_resumes (
 task_id uuid NOT NULL REFERENCES code_native_turns(task_id),
 generation integer NOT NULL CHECK(generation>1),
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32),
 checkpoint jsonb NOT NULL,
 PRIMARY KEY(task_id,generation)
);
REVOKE ALL ON code_native_resumes FROM PUBLIC,lumen_app;

CREATE OR REPLACE FUNCTION lumen_lock_code_native_turn(identity uuid, executing boolean DEFAULT true) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof code_native_turns; job tasks; item code_library;
BEGIN
 SELECT * INTO proof FROM code_native_turns WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.owner_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code turn not owned' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM users WHERE id=proof.owner_id AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code account unavailable' USING ERRCODE='42501'; END IF;
 IF executing AND proof.device_id IS NOT NULL THEN
  PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
  PERFORM lumen_lock_code_area(proof.device_id,'artifacts');
 END IF;
 SELECT * INTO item FROM code_library WHERE id=proof.entry_id FOR SHARE;
 SELECT * INTO job FROM tasks WHERE id=identity FOR SHARE;
 IF item.id IS NULL OR job.id IS NULL OR executing AND item.revision<>proof.entry_revision THEN
  RAISE EXCEPTION 'code entry changed' USING ERRCODE='42501'; END IF;
 item.revision:=proof.entry_revision;
 IF NOT executing THEN item.project_id:=proof.entry_project_id; END IF;
 IF job.generation>1 THEN
  SELECT r.contract_hash INTO proof.contract_hash FROM code_native_resumes r
  WHERE r.task_id=job.id AND r.generation=job.generation
    AND (NOT executing OR job.state NOT IN ('queued','running') OR r.checkpoint=job.engine_trace->'code_wait');
  IF NOT FOUND THEN RAISE EXCEPTION 'unconfirmed continuation' USING ERRCODE='42501'; END IF;
 END IF;
 IF job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_native_contract(job,item,proof.mode,proof.session_id) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'code turn contract changed' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $$;

-- Called only on the rows just advanced by the existing wait clock, before the outbox is released.
CREATE FUNCTION lumen_record_code_resume(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY INVOKER SET search_path=public,pg_temp AS $$
DECLARE
 job tasks; item code_library; proof code_native_turns; old_hash bytea; new_hash bytea;
 prior_user text := current_setting('lumen.user_id',true);
 checkpoint jsonb; members jsonb;
BEGIN
 SELECT * INTO STRICT proof FROM code_native_turns WHERE task_id=identity FOR SHARE;
 SELECT * INTO STRICT job FROM tasks WHERE id=identity FOR UPDATE;
 SELECT * INTO item FROM code_library WHERE id=proof.entry_id FOR SHARE;
 IF NOT FOUND OR job.actor_id IS DISTINCT FROM proof.owner_id OR job.state<>'queued'
    OR job.generation<2 OR lumen_run_blocked(job.id) THEN RETURN false; END IF;
 checkpoint:=job.engine_trace->'code_wait';
 SELECT jsonb_agg(id ORDER BY id) INTO members FROM tasks
 WHERE delegated_by=job.id AND delegated_generation=job.generation-1;
 IF members IS NULL OR checkpoint->'parts' IS DISTINCT FROM members
    OR checkpoint->'generation' IS DISTINCT FROM to_jsonb(job.generation-1)
    OR NOT EXISTS(SELECT 1 FROM code_native_projects WHERE entry_id=item.id AND owner_id=job.actor_id
                  AND head=checkpoint->>'head' FOR SHARE) THEN RETURN false; END IF;
 new_hash:=lumen_code_native_contract(job,item,proof.mode,proof.session_id);
 job.generation:=job.generation-1;
 IF job.generation=1 THEN old_hash:=proof.contract_hash;
 ELSE SELECT contract_hash INTO old_hash FROM code_native_resumes
      WHERE task_id=identity AND generation=job.generation; END IF;
 IF old_hash IS NULL OR new_hash IS NULL OR
    old_hash IS DISTINCT FROM lumen_code_native_contract(job,item,proof.mode,proof.session_id)
    THEN RETURN false; END IF;
 PERFORM set_config('lumen.user_id',proof.owner_id::text,true);
 INSERT INTO code_native_resumes VALUES(identity,job.generation+1,new_hash,checkpoint);
 IF NOT lumen_lock_code_native_turn(identity,true) THEN
   RAISE EXCEPTION 'no origin' USING ERRCODE='42501';
 END IF;
 PERFORM set_config('lumen.user_id',coalesce(prior_user,''),true);
 RETURN true;
EXCEPTION WHEN insufficient_privilege THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION lumen_record_code_resume(uuid) FROM PUBLIC,lumen_app;
