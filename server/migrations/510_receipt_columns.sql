-- The receipt of a PDF translation holds the whole row of its file, and every later reading compares it with the row of
-- today. A column added to files afterwards (505: taken) belongs to no receipt: with it, no translation from before
-- could be opened any more, and one under way could not end. So the receipt names its columns.
CREATE OR REPLACE FUNCTION public.lumen_receipt_file(job tasks, input files)
 RETURNS jsonb
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO 'pg_catalog', 'pg_temp'
AS $function$
 SELECT jsonb_object_agg(key,value) FROM jsonb_each(to_jsonb(input)) WHERE key=ANY(ARRAY[
  'id','author_id','name','mime','size','sha256','created','family','version','current','folder_id','trashed','revision',
  'updated','storage_target','purpose','saved_from','storage_key','upload_fingerprint','data_owner','owner_user_id',
  'owner_project_id'])
$function$;

-- As before, but the source is stored in the form it is compared in.
CREATE OR REPLACE FUNCTION public.lumen_bind_compose_pdf_task(identity uuid, input_value uuid, options_value jsonb, expected_origin text, csrf_value text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE job tasks; input_file files; session_value sessions; revision_value integer; contract_value bytea;
BEGIN
 SELECT * INTO session_value FROM sessions WHERE csrf=csrf_value AND user_id=lumen_uid()
 AND expires>clock_timestamp() FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF session absent' USING ERRCODE='42501'; END IF;
 IF session_value.device_id IS NOT NULL THEN
  PERFORM lumen_lock_desktop_session(session_value.device_id,csrf_value,expected_origin,'translate');
  SELECT permissions_revision INTO revision_value FROM devices WHERE id=session_value.device_id;
 ELSE
  PERFORM lumen_lock_task_result_reader(expected_origin,'browser',NULL,csrf_value,'tasks');
 END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 SELECT * INTO input_file FROM files WHERE id=input_value FOR SHARE;
 contract_value=lumen_compose_pdf_contract(job,input_file,options_value);
 IF job.id IS NULL OR input_file.id IS NULL OR job.tool_device_id IS DISTINCT FROM session_value.device_id
 OR job.state<>'queued' OR job.generation<>1 OR contract_value IS NULL OR NOT EXISTS
 (SELECT 1 FROM compose_pdf_inserts WHERE task_id=identity AND created_xact=pg_current_xact_id()) THEN
  RAISE EXCEPTION 'PDF job must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO compose_pdf_jobs(task_id,user_id,input_id,source,options,session_hash,device_id,
 permissions_revision,origin,contract_hash)
 VALUES(identity,lumen_uid(),input_value,lumen_receipt_file(job,input_file),options_value,session_value.token_hash,
 session_value.device_id,revision_value,expected_origin,contract_value);
 RETURN lumen_lock_compose_pdf_task(identity,expected_origin,true,csrf_value);
END $function$;
