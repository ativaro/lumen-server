-- A project chat delegates only its original device grants and immutable scope.
CREATE TABLE project_app_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL, device_id uuid NOT NULL,
 permissions_revision integer NOT NULL CHECK(permissions_revision>0),
 origin text NOT NULL, contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32)
);
REVOKE ALL ON project_app_tasks FROM PUBLIC,lumen_app;
CREATE TRIGGER project_app_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind='assistant' AND NEW.target='server' AND NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL
 AND (NEW.idempotency_key LIKE 'project-chat:%' OR NEW.parent_id IS NOT NULL))
EXECUTE FUNCTION lumen_record_desktop_task_insert();

CREATE FUNCTION lumen_lock_project_chat_device(device uuid,expected_revision integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE actual integer;
BEGIN
 PERFORM lumen_lock_desktop_device(device,'projects');
 SELECT permissions_revision INTO actual FROM devices WHERE id=device AND user_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR (expected_revision IS NOT NULL AND actual IS DISTINCT FROM expected_revision) THEN
  RAISE EXCEPTION 'project device permission changed' USING ERRCODE='42501';
 END IF;
 RETURN actual;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_project_chat_device(uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_project_chat_device(uuid,integer) TO lumen_app;

CREATE FUNCTION lumen_project_chat_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server' AND (job).tools_enabled
 AND (job).tool_device_id IS NOT NULL AND (job).context_ids='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).request_hash ~ '^[a-f0-9]{64}$'
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,(job).workspace_id,(job).tool_device_id,
  (job).prompt,(job).request_hash,(job).idempotency_key,(job).parent_id,(job).conversation_id,
  (job).attachments,(job).speech_language,p.project_id,p.project_revision,p.metadata,p.sources,p.selected)::text,'UTF8')) END
 FROM project_chat_contexts p WHERE p.task_id=(job).id
$$;
REVOKE ALL ON FUNCTION lumen_project_chat_contract(tasks) FROM PUBLIC;

CREATE FUNCTION lumen_lock_project_chat_task(identity uuid,expected_origin text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE proof project_app_tasks; job tasks; project_value uuid;
BEGIN
 SELECT * INTO proof FROM project_app_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() OR proof.origin IS DISTINCT FROM expected_origin THEN
  RAISE EXCEPTION 'project task origin unavailable' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_project_chat_device(proof.device_id,proof.permissions_revision);
 SELECT project_id INTO project_value FROM project_chat_contexts WHERE task_id=identity;
 PERFORM 1 FROM project_collections WHERE id=project_value AND lumen_collection_role(id) IS NOT NULL FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project access revoked' USING ERRCODE='42501'; END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_project_chat_contract(job) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'project task contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM workspaces w JOIN memberships m ON m.workspace_id=w.id
 WHERE w.id=job.workspace_id AND w.owner_id=lumen_uid() AND w.private
 AND m.user_id=lumen_uid() AND m.role IN ('manager','editor') FOR SHARE OF w,m;
 IF NOT FOUND THEN RAISE EXCEPTION 'project task destination revoked' USING ERRCODE='42501'; END IF;
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_project_chat_task(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_project_chat_task(uuid,text) TO lumen_app;

CREATE FUNCTION lumen_bind_project_chat_task(identity uuid,device uuid,expected_revision integer,expected_origin text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; proof project_app_tasks; inserted_xact xid8; contract bytea;
BEGIN
 IF expected_revision IS NULL OR expected_revision<1 THEN
  RAISE EXCEPTION 'project revision required' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_project_chat_device(device,expected_revision);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device THEN
  RAISE EXCEPTION 'project task not owned' USING ERRCODE='42501';
 END IF;
 SELECT * INTO proof FROM project_app_tasks WHERE task_id=identity;
 IF FOUND THEN
  IF proof.device_id IS DISTINCT FROM device OR proof.permissions_revision IS DISTINCT FROM expected_revision THEN
   RAISE EXCEPTION 'project task origin changed' USING ERRCODE='42501';
  END IF;
  RETURN lumen_lock_project_chat_task(identity,expected_origin);
 END IF;
 SELECT created_xact INTO inserted_xact FROM desktop_app_task_inserts WHERE task_id=identity FOR SHARE;
 contract:=lumen_project_chat_contract(job);
 IF NOT FOUND OR inserted_xact IS DISTINCT FROM pg_current_xact_id() OR job.state<>'queued'
 OR job.generation<>1 OR contract IS NULL THEN
  RAISE EXCEPTION 'project task must be created atomically' USING ERRCODE='42501';
 END IF;
 INSERT INTO project_app_tasks VALUES(identity,lumen_uid(),device,expected_revision,expected_origin,contract);
 RETURN lumen_lock_project_chat_task(identity,expected_origin);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_project_chat_task(uuid,uuid,integer,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_project_chat_task(uuid,uuid,integer,text) TO lumen_app;
