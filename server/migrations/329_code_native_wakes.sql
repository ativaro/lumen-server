-- A pending delegation lives as long as its routine. Its issued origin lives
-- with the immutable native turn, even after disposal of an ended routine.
CREATE TABLE code_native_wakes (
 routine_id uuid PRIMARY KEY REFERENCES routines(id) ON DELETE CASCADE,
 source_id uuid NOT NULL REFERENCES code_native_turns(task_id),
 receipt_id uuid NOT NULL,
 source_generation integer NOT NULL,
 head text NOT NULL,
 lineage text[] NOT NULL,
 settings bytea NOT NULL
);
REVOKE ALL ON code_native_wakes FROM PUBLIC,lumen_app;
ALTER TABLE code_native_turns ADD COLUMN wake_origin jsonb;

-- Exclude the moving schedule cursor, delivery bookkeeping and pause state.
CREATE FUNCTION lumen_wake_settings(r routines) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT sha256(convert_to(jsonb_build_array(r.id,r.user_id,r.data_owner,r.wake_conversation,
  r.name,r.kind,r.prompt,r.trigger,r.interval_minutes,r.cron,r.timezone,r.once,r.until,r.chain,
  r.after_foreign,r.awaits,r.senders,r.chat_id,r.words,r.mail_account,r.source_ids,r.service_refs)::text,'UTF8'))
$$;
REVOKE ALL ON FUNCTION lumen_wake_settings(routines) FROM PUBLIC,lumen_app;

-- The worker supplies the receipt of the current tool call, never a model-selected id.
CREATE FUNCTION lumen_record_code_wake(source uuid, gen integer, receipt uuid, wake uuid, sessions text[])
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT lumen_lock_code_native_turn(source,true) THEN RETURN false; END IF;
 INSERT INTO code_native_wakes AS w
 SELECT r.id,t.id,c.id,t.generation,p.head,sessions,lumen_wake_settings(r)
 FROM tasks t JOIN code_native_turns n ON n.task_id=t.id
 JOIN code_native_projects p ON p.entry_id=n.entry_id AND p.owner_id=t.actor_id
 JOIN assistant_tool_calls c ON c.task_id=t.id AND c.actor_id=t.actor_id
 JOIN routines r ON r.user_id=t.actor_id AND r.wake_conversation=t.conversation_id
 WHERE c.id=receipt AND c.name='lumen_wake' AND c.state='started'
 AND n.session_id=sessions[1] AND t.id=source AND t.generation=gen AND t.state='running' AND t.lease_until>clock_timestamp()
 AND r.id=wake AND r.origin='lumen' AND r.ended IS NULL AND r.enabled
 AND t.actor_id=lumen_uid() AND r.data_owner=t.data_owner
 ON CONFLICT (routine_id) DO UPDATE SET source_id=excluded.source_id,source_generation=excluded.source_generation,
    receipt_id=excluded.receipt_id,lineage=excluded.lineage,head=excluded.head,settings=excluded.settings;
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION lumen_record_code_wake(uuid,integer,uuid,uuid,text[]) FROM PUBLIC,lumen_app;

CREATE FUNCTION lumen_code_wake_digest(job tasks,item code_library,n code_native_turns)
RETURNS bytea LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN n.wake_origin IS NOT NULL AND n.task_id=job.id AND n.entry_id=item.id
 AND item.kind='code' AND NOT item.archived AND job.actor_id=item.owner_id AND n.owner_id=job.actor_id
 AND job.kind='assistant' AND job.target='server' AND NOT job.watched AND NOT job.manual_run
 AND job.engine_trace->'woken'='true'::jsonb AND job.parent_id IS NOT NULL
 AND job.context_ids='[]'::jsonb AND job.attachments='[]'::jsonb AND job.service_refs='[]'::jsonb
 AND job.history_snapshot='[]'::jsonb AND job.persona_choice='' AND job.media_file IS NULL
 AND job.photo_import_id IS NULL AND job.photo_recipe IS NULL
 AND (job.data_owner).user_id=job.actor_id AND (job.data_owner).project_id IS NULL
 AND (job.routine_id::text=n.wake_origin->>'routine' OR (job.routine_id IS NULL AND job.state IN ('completed','cancelled','failed','interrupted')))
 THEN sha256(convert_to(jsonb_build_array(job.id,job.actor_id,job.generation,job.prompt,job.request_hash,
 job.idempotency_key,job.data_owner,job.tool_device_id,job.model,job.tools_enabled,job.conversation_id,
 job.parent_id,job.routine_revision,job.engine_trace->'automation_origin',item.id,item.revision,item.project_id,
 n.mode,n.session_id,n.wake_origin)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_code_wake_digest(tasks,code_library,code_native_turns) FROM PUBLIC,lumen_app;

-- Preserve the original first-turn predicate. Only a previously bound wake
-- can have a parent; the normal browser/device binder cannot mint one.
CREATE OR REPLACE FUNCTION lumen_code_native_contract(job tasks, entry code_library, mode_value text, session_value text)
RETURNS bytea LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).parent_id IS NOT NULL THEN
 (SELECT lumen_code_wake_digest(job,entry,n) FROM code_native_turns n
  WHERE n.task_id=(job).id AND n.mode=mode_value AND n.session_id=session_value)
 WHEN (job).kind='assistant' AND (job).target='server'
 AND (job).actor_id=(entry).owner_id AND (entry).kind='code' AND NOT (entry).archived
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND jsonb_typeof((job).attachments)='array'
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).tools_enabled AND (job).persona_choice=''
 AND (job).idempotency_key LIKE 'code-native:'||(entry).id::text||':%'
 AND ((job).data_owner).user_id=(job).actor_id AND ((job).data_owner).project_id IS NULL
 THEN sha256(convert_to(jsonb_build_array((job).id,(job).actor_id,(job).generation,
  (job).prompt,(job).request_hash,(job).data_owner,(job).tool_device_id,(job).model,
  (job).attachments,(entry).id,(entry).owner_id,(entry).revision,(entry).project_id,
  mode_value,session_value)::text,'UTF8')) END
$$;

-- Called inside the ordinary scheduler's transaction, for its own new row
-- after mark(Clock) and before the outbox. The locked time is supplied before
-- the schedule advances. Event occurrences carry their existing event key.
CREATE FUNCTION lumen_issue_code_wake(identity uuid, locked_at text)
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
    AND task_id=src.id AND state='completed' AND name='lumen_wake' AND actor_id=r.user_id FOR SHARE)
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
