-- A Code turn that waited for the model provider goes on in its next generation from its own private history, like
-- one that waited for subtasks; it has none then (`checkpoint.parts` is empty). Called only by the worker on the row it
-- just advanced, before the outbox is released (`subtask::tick`, `taskexec_later::postpone`).
CREATE OR REPLACE FUNCTION lumen_record_code_resume(identity uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY INVOKER SET search_path=public,pg_temp AS $$
DECLARE
 job tasks; item code_library; proof code_native_turns; old_hash bytea; new_hash bytea;
 prior_user text := current_setting('lumen.user_id',true);
 checkpoint jsonb; members jsonb; provider boolean;
BEGIN
 SELECT * INTO STRICT proof FROM code_native_turns WHERE task_id=identity FOR SHARE;
 SELECT * INTO STRICT job FROM tasks WHERE id=identity FOR UPDATE;
 SELECT * INTO item FROM code_library WHERE id=proof.entry_id FOR SHARE;
 IF NOT FOUND OR job.actor_id IS DISTINCT FROM proof.owner_id OR job.state<>'queued'
    OR job.generation<2 THEN RETURN false; END IF;
 checkpoint:=job.engine_trace->'code_wait';
 SELECT coalesce(jsonb_agg(id ORDER BY id),'[]'::jsonb) INTO members FROM tasks
 WHERE delegated_by=job.id AND delegated_generation=job.generation-1;
 -- What the run holds for the person waits with it, as in every run that waits for its provider.
 provider:=members='[]'::jsonb AND job.engine_trace#>'{waited,generation}' IS NOT DISTINCT FROM to_jsonb(job.generation-1);
 IF NOT provider AND (members='[]'::jsonb OR lumen_run_blocked(job.id)) THEN RETURN false; END IF;
 IF checkpoint->'parts' IS DISTINCT FROM members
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
