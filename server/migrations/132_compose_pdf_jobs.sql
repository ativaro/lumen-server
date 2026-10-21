-- PDF is a separate typed contract; SQL123 remains exclusively plain text.
CREATE TABLE compose_pdf_jobs (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id),
 input_id uuid NOT NULL UNIQUE REFERENCES files(id),
 source jsonb NOT NULL,
 options jsonb NOT NULL,
 session_hash text NOT NULL,
 device_id uuid,
 permissions_revision integer,
 origin text NOT NULL,
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32),
 output_id uuid UNIQUE REFERENCES files(id),
 output jsonb,
 report jsonb,
 CHECK((device_id IS NULL AND permissions_revision IS NULL) OR
       (device_id IS NOT NULL AND permissions_revision>0)),
 CHECK((output_id IS NULL)=(report IS NULL)),
 CHECK((output_id IS NULL)=(output IS NULL))
);
REVOKE ALL ON compose_pdf_jobs FROM PUBLIC,lumen_app;

CREATE TABLE compose_pdf_inserts (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 created_xact xid8 NOT NULL
);
REVOKE ALL ON compose_pdf_inserts FROM PUBLIC,lumen_app;
CREATE FUNCTION lumen_record_compose_pdf_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO compose_pdf_inserts VALUES(NEW.id,pg_current_xact_id()); RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_record_compose_pdf_insert() FROM PUBLIC;
CREATE TRIGGER compose_pdf_insert AFTER INSERT ON tasks FOR EACH ROW
WHEN(NEW.kind='compose_pdf') EXECUTE FUNCTION lumen_record_compose_pdf_insert();

CREATE FUNCTION lumen_compose_pdf_contract(job tasks, input_file files, options_value jsonb) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='compose_pdf' AND (job).target='server' AND NOT (job).tools_enabled
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL AND (job).photo_import_id IS NULL
 AND (job).photo_recipe IS NULL AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND (input_file).author_id=(job).actor_id AND (input_file).workspace_id=(job).workspace_id
 AND (input_file).purpose='context' AND (input_file).mime='application/pdf'
 AND (input_file).size BETWEEN 1 AND 52428800 AND (input_file).sha256 ~ '^[a-f0-9]{64}$'
 AND (input_file).version=1 AND (input_file).current AND NOT (input_file).trashed
 AND jsonb_typeof(options_value)='object' AND options_value-ARRAY['mode','language','style']='{}'::jsonb
 AND options_value ?& ARRAY['mode','language','style']
 AND options_value->>'mode' IN ('translate','rewrite','correct')
 AND jsonb_typeof(options_value->'language')='string' AND length(options_value->>'language')<=100
 AND jsonb_typeof(options_value->'style')='string' AND length(options_value->>'style')<=100
 AND (options_value->>'mode'<>'translate' OR length(trim(options_value->>'language'))>0)
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,(job).workspace_id,(job).tool_device_id,
 (job).prompt,(job).request_hash,(job).idempotency_key,to_jsonb(input_file),options_value)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_compose_pdf_contract(tasks,files,jsonb) FROM PUBLIC;

CREATE FUNCTION lumen_lock_compose_pdf_task(identity uuid, expected_origin text,
 request_access boolean DEFAULT false, request_csrf text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof compose_pdf_jobs; job tasks; input_file files; live_csrf text; live_device uuid;
BEGIN
 SELECT * INTO proof FROM compose_pdf_jobs WHERE task_id=identity;
 IF NOT FOUND THEN
  IF EXISTS(SELECT 1 FROM tasks WHERE id=identity AND kind='compose_pdf') THEN
   RAISE EXCEPTION 'PDF job not bound' USING ERRCODE='42501';
  END IF;
  RETURN NULL;
 END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() OR proof.origin IS DISTINCT FROM expected_origin THEN
  RAISE EXCEPTION 'PDF actor changed' USING ERRCODE='42501';
 END IF;
 SELECT csrf,device_id INTO live_csrf,live_device FROM sessions
 WHERE token_hash=proof.session_hash AND user_id=proof.user_id AND expires>clock_timestamp() FOR SHARE;
 IF NOT FOUND OR live_device IS DISTINCT FROM proof.device_id OR
 (request_access AND request_csrf IS DISTINCT FROM live_csrf) THEN
  RAISE EXCEPTION 'PDF session revoked' USING ERRCODE='42501';
 END IF;
 IF proof.device_id IS NOT NULL THEN
  PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,'translate');
  PERFORM 1 FROM devices WHERE id=proof.device_id AND permissions_revision=proof.permissions_revision FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'PDF device revision changed' USING ERRCODE='42501'; END IF;
 ELSE
  PERFORM lumen_lock_task_result_reader(expected_origin,'browser',NULL,live_csrf,'tasks');
 END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 SELECT * INTO input_file FROM files WHERE id=proof.input_id FOR SHARE;
 IF job.id IS NULL OR input_file.id IS NULL OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR to_jsonb(input_file) IS DISTINCT FROM proof.source
 OR lumen_compose_pdf_contract(job,input_file,proof.options) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'PDF source or contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces w JOIN memberships m ON m.workspace_id=w.id
 WHERE w.id=job.workspace_id AND w.owner_id=lumen_uid() AND w.private AND m.user_id=lumen_uid()
 AND m.role IN ('manager','editor') FOR SHARE OF w,m;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF destination revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM compose_pdf_jobs WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF binding changed' USING ERRCODE='42501'; END IF;
 -- A source/destination lock wait must not retain an expired cookie.
 PERFORM 1 FROM sessions WHERE token_hash=proof.session_hash AND expires>clock_timestamp();
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF session expired' USING ERRCODE='42501'; END IF;
 RETURN jsonb_build_object('input_id',proof.input_id,'source',proof.source,'options',proof.options,
                          'output_id',proof.output_id,'report',proof.report);
END $$;
REVOKE ALL ON FUNCTION lumen_lock_compose_pdf_task(uuid,text,boolean,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_compose_pdf_task(uuid,text,boolean,text) TO lumen_app;

CREATE FUNCTION lumen_bind_compose_pdf_task(identity uuid, input_value uuid, options_value jsonb,
 expected_origin text, csrf_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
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
 VALUES(identity,lumen_uid(),input_value,to_jsonb(input_file),options_value,session_value.token_hash,
 session_value.device_id,revision_value,expected_origin,contract_value);
 RETURN lumen_lock_compose_pdf_task(identity,expected_origin,true,csrf_value);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_compose_pdf_task(uuid,uuid,jsonb,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_compose_pdf_task(uuid,uuid,jsonb,text,text) TO lumen_app;

CREATE FUNCTION lumen_finish_compose_pdf_task(identity uuid, expected_origin text,
 generation_value integer, output_value uuid, report_value jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; result_file files;
BEGIN
 PERFORM lumen_lock_compose_pdf_task(identity,expected_origin);
 SELECT * INTO job FROM tasks WHERE id=identity FOR UPDATE;
 SELECT * INTO result_file FROM files WHERE id=output_value FOR SHARE;
 IF job.state<>'running' OR job.generation<>generation_value OR job.lease_until<=clock_timestamp()
 OR result_file.id IS NULL OR result_file.purpose<>'task_result' OR result_file.mime<>'application/pdf'
 OR result_file.author_id<>job.actor_id OR result_file.workspace_id<>job.workspace_id
 OR result_file.size NOT BETWEEN 1 AND 67108864 OR result_file.sha256 !~ '^[a-f0-9]{64}$'
 OR result_file.version<>1 OR NOT result_file.current OR result_file.trashed
 OR jsonb_typeof(report_value)<>'object' OR octet_length(report_value::text)>1048576 THEN
  RAISE EXCEPTION 'PDF result not current' USING ERRCODE='42501';
 END IF;
 UPDATE compose_pdf_jobs SET output_id=output_value,output=to_jsonb(result_file),report=report_value
 WHERE task_id=identity AND output_id IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF result already published' USING ERRCODE='42501'; END IF;
 UPDATE tasks SET state='completed',result='PDF fertig.',revision=revision+1,updated=now(),lease_until=NULL
 WHERE id=identity;
 PERFORM lumen_lock_compose_pdf_task(identity,expected_origin);
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_finish_compose_pdf_task(uuid,text,integer,uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_finish_compose_pdf_task(uuid,text,integer,uuid,jsonb) TO lumen_app;

CREATE FUNCTION lumen_read_compose_pdf_task(identity uuid, expected_origin text,
 reader_kind text, reader_device uuid, reader_csrf text, reader_area text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof compose_pdf_jobs; job tasks; source_file files; output_file files;
BEGIN
 SELECT * INTO proof FROM compose_pdf_jobs WHERE task_id=identity;
 IF NOT FOUND THEN
  IF EXISTS(SELECT 1 FROM tasks WHERE id=identity AND kind='compose_pdf') THEN
   RAISE EXCEPTION 'PDF job not bound' USING ERRCODE='42501';
  END IF;
  RETURN NULL;
 END IF;
 IF reader_kind='legacy' OR proof.user_id IS DISTINCT FROM lumen_uid() OR
 proof.origin IS DISTINCT FROM expected_origin THEN
  RAISE EXCEPTION 'PDF result outside actor' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 SELECT * INTO source_file FROM files WHERE id=proof.input_id FOR SHARE;
 IF job.id IS NULL OR source_file.id IS NULL OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR to_jsonb(source_file) IS DISTINCT FROM proof.source
 OR lumen_compose_pdf_contract(job,source_file,proof.options) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'PDF source or contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces w JOIN memberships m ON m.workspace_id=w.id
 WHERE w.id=job.workspace_id AND w.owner_id=lumen_uid() AND w.private AND m.user_id=lumen_uid()
 FOR SHARE OF w,m;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF destination revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM compose_pdf_jobs WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF binding changed' USING ERRCODE='42501'; END IF;
 IF proof.output_id IS NOT NULL THEN
  SELECT * INTO output_file FROM files WHERE id=proof.output_id FOR SHARE;
  IF output_file.id IS NULL OR to_jsonb(output_file) IS DISTINCT FROM proof.output OR job.state<>'completed' THEN
   RAISE EXCEPTION 'PDF output changed' USING ERRCODE='42501';
  END IF;
 END IF;
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 RETURN jsonb_build_object('input_id',proof.input_id,'source',proof.source,'options',proof.options,
                          'output_id',proof.output_id,'output',proof.output,'report',proof.report);
END $$;
REVOKE ALL ON FUNCTION lumen_read_compose_pdf_task(uuid,text,text,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_read_compose_pdf_task(uuid,text,text,uuid,text,text) TO lumen_app;

CREATE FUNCTION lumen_compose_pdf_file_task(identity uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=public,pg_temp AS $$
 SELECT task_id FROM compose_pdf_jobs WHERE user_id=lumen_uid() AND (input_id=identity OR output_id=identity)
$$;
REVOKE ALL ON FUNCTION lumen_compose_pdf_file_task(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_compose_pdf_file_task(uuid) TO lumen_app;
