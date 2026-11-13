-- no-workspaces (13.11.2026): remove the pre-cutover owner provenance that 158 kept for old receipts.
-- Runs inside one transaction (the migration runner does; by hand: psql -1). Idempotent and a no-op
-- on databases without the legacy columns or rows.
--
-- Contract hashes, PDF snapshots and audio recording proofs are rewritten only where they are valid
-- under the old definition, so an already invalid binding never becomes valid. tasks.request_hash
-- and note_receipts.fingerprint stay: their preimage is the original request body, which is not
-- stored. Replaying a pre-cutover idempotency key or note operation therefore answers 409.

-- 1. Remember which legacy bindings the current definitions accept.
CREATE TEMP TABLE no_workspaces_valid(kind text, task_id uuid, PRIMARY KEY(kind,task_id));
DO $$
BEGIN
 IF EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
   AND table_name='tasks' AND column_name='legacy_receipt_owner') THEN
  INSERT INTO no_workspaces_valid SELECT 'desktop',b.task_id FROM public.desktop_app_tasks b
   JOIN public.tasks t ON t.id=b.task_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_desktop_text_contract(t);
  INSERT INTO no_workspaces_valid SELECT 'plan',b.task_id FROM public.code_plan_tasks b
   JOIN public.tasks t ON t.id=b.task_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_desktop_text_contract(t);
  INSERT INTO no_workspaces_valid SELECT 'tool',b.task_id FROM public.code_tool_tasks b
   JOIN public.tasks t ON t.id=b.task_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_code_tool_contract(t);
  INSERT INTO no_workspaces_valid SELECT 'project',b.task_id FROM public.project_app_tasks b
   JOIN public.tasks t ON t.id=b.task_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_project_chat_contract(t);
  INSERT INTO no_workspaces_valid SELECT 'audio',b.task_id FROM public.audio_desktop_tasks b
   JOIN public.tasks t ON t.id=b.task_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_audio_contract(t);
  INSERT INTO no_workspaces_valid SELECT 'pdf',b.task_id FROM public.compose_pdf_jobs b
   JOIN public.tasks t ON t.id=b.task_id JOIN public.files f ON f.id=b.input_id
   WHERE t.legacy_receipt_owner IS NOT NULL AND b.contract_hash=public.lumen_compose_pdf_contract(t,f,b.options);
 END IF;
END $$;

-- 2. Contract and snapshot functions bind the actual data owner only.
CREATE OR REPLACE FUNCTION public.lumen_receipt_file(job tasks, input files)
 RETURNS jsonb
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
 SELECT to_jsonb(input)
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_desktop_text_contract(job tasks)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind='text_transform' AND (job).target='server'
 AND NOT (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,(job).speech_language)::text,'UTF8')) END
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_code_tool_contract(job tasks)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server'
 AND (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,
  (job).context_ids,(job).attachments,(job).speech_language)::text,'UTF8')) END
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_project_chat_contract(job tasks)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server' AND (job).tools_enabled
 AND (job).tool_device_id IS NOT NULL AND (job).context_ids='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),(job).tool_device_id,
  (job).prompt,(job).request_hash,(job).idempotency_key,(job).parent_id,(job).conversation_id,
  (job).attachments,(job).speech_language,p.project_id,p.project_revision,p.metadata,p.sources,p.selected)::text,'UTF8')) END
 FROM project_chat_contexts p WHERE p.task_id=(job).id
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_audio_contract(job tasks)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind IN ('transcription','speech','radio_script','meeting_summary')
 AND (job).target='server' AND NOT (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND ((job).model IS NULL OR (job).kind IN ('meeting_summary','radio_script'))
 AND (job).persona_choice='' AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND ((job).kind='transcription')=((job).media_file IS NOT NULL)
 THEN sha256(convert_to((jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),(job).tool_device_id,
  (job).kind,(job).prompt,(job).request_hash,(job).idempotency_key,(job).media_file,
  (job).speech_language,(job).context_ids,(job).attachments)
  -- Keep existing default-model task proofs valid; bind every explicit model to its task.
  || CASE WHEN (job).model IS NULL THEN '[]'::jsonb ELSE jsonb_build_array((job).model) END)::text,'UTF8')) END
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_compose_pdf_contract(job tasks, input_file files, options_value jsonb)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind='compose_pdf' AND (job).target='server' AND NOT (job).tools_enabled
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL AND (job).photo_import_id IS NULL
 AND (job).photo_recipe IS NULL AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND (input_file).author_id=(job).actor_id AND (input_file).data_owner=(job).data_owner
 AND (input_file).purpose='context' AND (input_file).mime='application/pdf'
 AND (input_file).size BETWEEN 1 AND 52428800 AND (input_file).sha256 ~ '^[a-f0-9]{64}$'
 AND (input_file).version=1 AND (input_file).current AND NOT (input_file).trashed
 AND jsonb_typeof(options_value)='object' AND options_value-ARRAY['mode','language','style']='{}'::jsonb
 AND options_value ?& ARRAY['mode','language','style']
 AND options_value->>'mode' IN ('translate','rewrite','correct')
 AND jsonb_typeof(options_value->'language')='string' AND length(options_value->>'language')<=100
 AND jsonb_typeof(options_value->'style')='string' AND length(options_value->>'style')<=100
 AND (options_value->>'mode'<>'translate' OR length(trim(options_value->>'language'))>0)
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,lumen_data_key((job).data_owner),(job).tool_device_id,
 (job).prompt,(job).request_hash,(job).idempotency_key,lumen_receipt_file(job,input_file),options_value)::text,'UTF8')) END
$function$
;

CREATE OR REPLACE FUNCTION public.lumen_audio_task(identity uuid, original_authority boolean DEFAULT true)
 RETURNS integer
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE proof audio_desktop_tasks; job tasks; source files;
BEGIN
 SELECT * INTO proof FROM audio_desktop_tasks WHERE task_id=identity;
 IF NOT FOUND THEN RETURN NULL; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'audio task actor changed' USING ERRCODE='42501';
 END IF;
 IF original_authority THEN PERFORM lumen_audio_device(proof.device_id,proof.permissions_revision); END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_audio_contract(job) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'audio task contract changed' USING ERRCODE='42501';
 END IF;
 IF job.media_file IS NOT NULL THEN
  SELECT * INTO source FROM files WHERE id=job.media_file AND NOT trashed FOR SHARE;
  IF NOT FOUND OR lumen_data_role(source.data_owner) IS NULL
  OR lumen_audio_recording(source) IS DISTINCT FROM proof.recording THEN
   RAISE EXCEPTION 'audio recording changed' USING ERRCODE='42501';
  END IF;
 END IF;
 PERFORM 1 FROM audio_desktop_tasks WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'audio task binding changed' USING ERRCODE='42501'; END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 IF original_authority THEN PERFORM lumen_audio_device(proof.device_id,proof.permissions_revision); END IF;
 RETURN proof.permissions_revision;
END $function$
;

-- 3. Rewrite exactly the bindings accepted in step 1; strip the old owner from stored snapshots.
DO $$
BEGIN
 IF EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema='public'
   AND table_name='tasks' AND column_name='legacy_receipt_owner') THEN
  UPDATE public.desktop_app_tasks b SET contract_hash=public.lumen_desktop_text_contract(t)
   FROM public.tasks t, no_workspaces_valid v WHERE v.kind='desktop' AND v.task_id=b.task_id AND t.id=b.task_id;
  UPDATE public.code_plan_tasks b SET contract_hash=public.lumen_desktop_text_contract(t)
   FROM public.tasks t, no_workspaces_valid v WHERE v.kind='plan' AND v.task_id=b.task_id AND t.id=b.task_id;
  UPDATE public.code_tool_tasks b SET contract_hash=public.lumen_code_tool_contract(t)
   FROM public.tasks t, no_workspaces_valid v WHERE v.kind='tool' AND v.task_id=b.task_id AND t.id=b.task_id;
  UPDATE public.project_app_tasks b SET contract_hash=public.lumen_project_chat_contract(t)
   FROM public.tasks t, no_workspaces_valid v WHERE v.kind='project' AND v.task_id=b.task_id AND t.id=b.task_id;
  UPDATE public.audio_desktop_tasks b SET contract_hash=public.lumen_audio_contract(t)
   FROM public.tasks t, no_workspaces_valid v WHERE v.kind='audio' AND v.task_id=b.task_id AND t.id=b.task_id;
  UPDATE public.compose_pdf_jobs b SET contract_hash=public.lumen_compose_pdf_contract(t,f,b.options)
   FROM public.tasks t, public.files f, no_workspaces_valid v
   WHERE v.kind='pdf' AND v.task_id=b.task_id AND t.id=b.task_id AND f.id=b.input_id;
  -- The old snapshot replaced the file owner by the job's old owner, and only when both owners
  -- were the job's personal owner; restoring the job's owner is its exact inverse.
  UPDATE public.compose_pdf_jobs b SET source=CASE WHEN b.source->>'workspace_id'=t.legacy_receipt_owner::text
    THEN (b.source-'workspace_id')||jsonb_build_object('data_owner',to_jsonb(t.data_owner),
      'owner_user_id',(t.data_owner).user_id,'owner_project_id',(t.data_owner).project_id)
    ELSE (b.source-'workspace_id')||jsonb_build_object('data_owner',NULL) END
   FROM public.tasks t WHERE t.id=b.task_id AND b.source ? 'workspace_id';
  UPDATE public.compose_pdf_jobs b SET output=CASE WHEN b.output->>'workspace_id'=t.legacy_receipt_owner::text
    THEN (b.output-'workspace_id')||jsonb_build_object('data_owner',to_jsonb(t.data_owner),
      'owner_user_id',(t.data_owner).user_id,'owner_project_id',(t.data_owner).project_id)
    ELSE (b.output-'workspace_id')||jsonb_build_object('data_owner',NULL) END
   FROM public.tasks t WHERE t.id=b.task_id AND b.output ? 'workspace_id';
  -- The old recording proof kept the old owner key; the checked recording owner is its replacement.
  UPDATE public.audio_desktop_tasks b SET recording=jsonb_set(b.recording,'{1}',
    CASE WHEN b.legacy_recording_data_owner IS NULL THEN 'null'::jsonb
    ELSE to_jsonb(public.lumen_data_key(b.legacy_recording_data_owner)) END)
   FROM public.tasks t WHERE t.id=b.task_id AND t.legacy_receipt_owner IS NOT NULL
   AND jsonb_typeof(b.recording)='array';
 END IF;
END $$;
DROP TABLE no_workspaces_valid;

-- 4. Provenance guards, columns and the old upload keys.
DROP TRIGGER IF EXISTS keep_receipt_owner ON public.tasks;
DROP TRIGGER IF EXISTS keep_note_receipt_owner ON public.note_receipts;
DROP FUNCTION IF EXISTS public.lumen_keep_receipt_owner();
DROP FUNCTION IF EXISTS public.lumen_keep_note_receipt_owner();
ALTER TABLE public.tasks DROP COLUMN IF EXISTS legacy_receipt_owner;
ALTER TABLE public.note_receipts DROP COLUMN IF EXISTS legacy_create_owner,
 DROP COLUMN IF EXISTS legacy_create_data_owner;
ALTER TABLE public.audio_desktop_tasks DROP COLUMN IF EXISTS legacy_recording_data_owner;
UPDATE public.drive_uploads SET metadata=metadata-'workspace'-'workspace_id'
 WHERE metadata ?| ARRAY['workspace','workspace_id'];
