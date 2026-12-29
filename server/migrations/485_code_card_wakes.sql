-- A settled card delegates its own turn to the same clock as an explicit wake.
-- Only the worker can record either proof. Keep the settings, head, session, material
-- and device checks of 329, including the second receipt check at issue time.
CREATE OR REPLACE FUNCTION lumen_record_code_wake(source uuid, gen integer, receipt uuid, wake uuid, sessions text[])
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT lumen_lock_code_native_turn(source,true) THEN RETURN false; END IF;
 INSERT INTO code_native_wakes AS w
 SELECT r.id,t.id,c.id,t.generation,p.head,sessions,lumen_wake_settings(r)
 FROM tasks t JOIN code_native_turns n ON n.task_id=t.id
 JOIN code_native_projects p ON p.entry_id=n.entry_id AND p.owner_id=t.actor_id
 JOIN assistant_tool_calls c ON c.task_id=t.id AND c.actor_id=t.actor_id
 JOIN routines r ON r.user_id=t.actor_id AND r.wake_conversation=t.conversation_id
 WHERE n.session_id=sessions[1] AND t.id=source
 AND ((c.id=receipt AND c.name='lumen_wake' AND c.state='started'
       AND t.generation=gen AND t.state='running' AND t.lease_until>clock_timestamp())
   OR (receipt IS NULL AND gen IS NULL AND r.once AND c.state='completed'
       AND EXISTS (SELECT 1 FROM acts a WHERE a.id=c.id AND a.task_id=t.id AND a.user_id=t.actor_id
                   AND a.kind='tool' AND a.asked AND a.decided IS NOT NULL AND a.step->>'tool'=c.name)))
 AND r.id=wake AND r.origin='lumen' AND r.ended IS NULL AND r.enabled
 AND t.actor_id=lumen_uid() AND r.data_owner=t.data_owner
 ORDER BY c.id LIMIT 1
 ON CONFLICT (routine_id) DO UPDATE SET source_id=excluded.source_id,source_generation=excluded.source_generation,
    receipt_id=excluded.receipt_id,lineage=excluded.lineage,head=excluded.head,settings=excluded.settings;
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION lumen_record_code_wake(uuid,integer,uuid,uuid,text[]) FROM PUBLIC,lumen_app;

CREATE OR REPLACE FUNCTION lumen_issue_code_wake(identity uuid, locked_at text)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path=public,pg_temp AS $$
DECLARE job tasks; src tasks; proof code_native_turns; parent code_native_turns;
        item code_library; r routines; link code_native_wakes;
BEGIN
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() AND generation=1 AND state='queued'
    AND xmin=pg_current_xact_id()::xid FOR UPDATE;
 IF NOT FOUND OR EXISTS(SELECT 1 FROM outbox WHERE task_id=identity) THEN RETURN false; END IF;
 SELECT * INTO r FROM routines WHERE id=job.routine_id AND user_id=job.actor_id AND origin='lumen'
    AND revision=job.routine_revision AND enabled AND ended IS NULL AND wake_conversation=job.conversation_id FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO link FROM code_native_wakes WHERE routine_id=r.id AND settings=lumen_wake_settings(r) FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT * INTO src FROM tasks WHERE id=link.source_id AND actor_id=r.user_id AND state='completed'
   AND conversation_id=job.conversation_id AND NOT dismissed FOR SHARE;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE id=link.receipt_id
    AND task_id=src.id AND state='completed' AND actor_id=r.user_id
    AND (name='lumen_wake' OR EXISTS (
      SELECT 1 FROM acts a WHERE a.id=link.receipt_id AND a.task_id=src.id AND a.user_id=r.user_id
      AND a.kind='tool' AND a.asked AND a.decided IS NOT NULL AND a.step->>'tool'=assistant_tool_calls.name))
    FOR SHARE)
    OR NOT lumen_lock_code_native_turn(link.source_id,true) THEN RETURN false; END IF;
 SELECT * INTO STRICT proof FROM code_native_turns WHERE task_id=src.id;
 SELECT * INTO parent FROM code_native_turns WHERE task_id=job.parent_id AND entry_id=proof.entry_id
    AND session_id=proof.session_id AND owner_id=r.user_id AND mode=proof.mode
    AND device_id IS NOT DISTINCT FROM proof.device_id AND permissions_revision IS NOT DISTINCT FROM proof.permissions_revision;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM tasks WHERE id=parent.task_id AND state='completed'
    AND conversation_id=job.conversation_id AND NOT dismissed AND model IS NOT DISTINCT FROM src.model)
    OR NOT lumen_lock_code_native_turn(parent.task_id,true) THEN RETURN false; END IF;
 SELECT * INTO item FROM code_library WHERE id=proof.entry_id AND owner_id=r.user_id FOR UPDATE NOWAIT;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM code_native_projects WHERE entry_id=proof.entry_id
    AND owner_id=r.user_id AND head=link.head FOR SHARE) THEN RETURN false; END IF;
 -- A different conversation is still using the project. The clock can try
 -- the same occurrence again, with a fresh proof, when the project is free.
 IF EXISTS(SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
       WHERE n.entry_id=proof.entry_id AND t.state IN ('queued','running','waiting_approval')) THEN RETURN NULL; END IF;
 UPDATE tasks SET model=src.model,tool_device_id=proof.device_id WHERE id=identity RETURNING * INTO job;
 proof.wake_origin:=jsonb_build_object('routine',r.id,'source',src.id,'generation',link.source_generation,
    'parent_snapshot',(SELECT engine_trace->'code_snapshot' FROM tasks WHERE id=parent.task_id),
    'receipt',link.receipt_id,'lineage',link.lineage,'head',link.head,'due',locked_at,'occurrence',job.idempotency_key);
 proof.task_id:=identity;
 proof.contract_hash:=lumen_code_wake_digest(job,item,proof);
 IF proof.contract_hash IS NULL THEN RAISE EXCEPTION 'invalid wake contract' USING ERRCODE='42501'; END IF;
 INSERT INTO code_native_turns(task_id,entry_id,owner_id,entry_revision,entry_project_id,mode,session_id,
     device_id,permissions_revision,contract_hash,wake_origin)
 VALUES(identity,item.id,item.owner_id,item.revision,item.project_id,proof.mode,proof.session_id,
     proof.device_id,proof.permissions_revision,proof.contract_hash,proof.wake_origin);
 RETURN lumen_lock_code_native_turn(identity,true);
EXCEPTION WHEN insufficient_privilege THEN RETURN false;
END $$;
REVOKE ALL ON FUNCTION lumen_issue_code_wake(uuid,text) FROM PUBLIC,lumen_app;
