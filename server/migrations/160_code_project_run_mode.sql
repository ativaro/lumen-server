-- Immutable per-run authority. Existing runs keep their original build contract.
ALTER TABLE code_project_runs ADD COLUMN mode text NOT NULL DEFAULT 'build'
 CHECK(mode IN ('plan','build'));
ALTER TABLE code_project_runs ADD COLUMN seed_run_id uuid REFERENCES code_project_runs(id);
-- Existing column-level UPDATE grants deliberately do not include mode.


-- Extend the direct-ownership contract after157–159; no ownership migration here.
CREATE OR REPLACE FUNCTION public.lumen_code_project_contract(run code_project_runs, job tasks, entry code_library)
 RETURNS bytea
 LANGUAGE sql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server'
 AND (job).actor_id=(run).owner_id
 AND (entry).owner_id=(run).owner_id
 AND (entry).kind='code' AND (entry).revision=(run).entry_revision
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb
 AND CASE WHEN jsonb_typeof((job).attachments)='array' THEN jsonb_array_length((job).attachments)<=20 ELSE false END
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).idempotency_key='coding:'||(run).id::text
 THEN sha256(convert_to(jsonb_build_array((run).id,(run).entry_id,(run).owner_id,
  (run).task_id,(run).generation,(run).entry_revision,(run).repo_revision,
  (run).idempotency_key,(run).request_hash,(run).base_snapshot,(entry).project_id,
  COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),(job).prompt,(job).request_hash,(job).tool_device_id,(job).tools_enabled)::text || CASE WHEN (run).manual_snapshot IS NULL THEN '' ELSE (run).manual_snapshot::text END
  -- Preserve the exact historical empty-build proof; bind all new run authority.
  || CASE WHEN (run).mode='build' AND (run).seed_run_id IS NULL AND (job).attachments='[]'::jsonb THEN ''
     ELSE jsonb_build_object('version',1,'mode',(run).mode,'seed_run_id',(run).seed_run_id,
                            'attachments',(job).attachments)::text END,'UTF8')) END
$function$;
