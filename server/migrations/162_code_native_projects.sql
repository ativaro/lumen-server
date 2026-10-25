-- Real project files live in the private app-data/code-projects Git trees.
CREATE TABLE code_native_projects (
 entry_id uuid PRIMARY KEY,
 owner_id uuid NOT NULL,
 head text NOT NULL CHECK(head ~ '^[0-9a-f]{40,64}$'),
 applied_through timestamptz,
 FOREIGN KEY(entry_id,owner_id) REFERENCES code_library(id,owner_id)
);
ALTER TABLE code_native_projects ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_native_project_owner ON code_native_projects FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
  SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.kind IN ('code','app') AND NOT e.archived));
GRANT SELECT,INSERT ON code_native_projects TO lumen_app;
GRANT UPDATE(head,applied_through) ON code_native_projects TO lumen_app;

CREATE TABLE code_native_apps (
 entry_id uuid PRIMARY KEY,
 owner_id uuid NOT NULL,
 source_entry_id uuid NOT NULL,
 source_path text NOT NULL,
 sha256 text NOT NULL CHECK(sha256 ~ '^[a-f0-9]{64}$'),
 command text NOT NULL,
 ports jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(ports)='array'),
 connect_ports jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(connect_ports)='array'),
 FOREIGN KEY(entry_id,owner_id) REFERENCES code_library(id,owner_id),
 FOREIGN KEY(source_entry_id,owner_id) REFERENCES code_library(id,owner_id)
);
ALTER TABLE code_native_apps ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_native_app_owner ON code_native_apps FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active());
GRANT SELECT,INSERT ON code_native_apps TO lumen_app;

CREATE TABLE code_native_turns (
 task_id uuid PRIMARY KEY REFERENCES tasks(id),
 entry_id uuid NOT NULL,
 owner_id uuid NOT NULL REFERENCES users(id),
 entry_revision integer NOT NULL CHECK(entry_revision>0),
 entry_project_id uuid,
 mode text NOT NULL CHECK(mode IN ('plan','build')),
 session_id text NOT NULL CHECK(session_id ~ '^ses_[a-zA-Z0-9]+$'),
 device_id uuid,
 permissions_revision integer,
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32),
 created timestamptz NOT NULL DEFAULT now(),
 CHECK((device_id IS NULL)=(permissions_revision IS NULL))
);
ALTER TABLE code_native_turns ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_native_read ON code_native_turns FOR SELECT
 USING(owner_id=lumen_uid() AND lumen_code_account_active());
REVOKE ALL ON code_native_turns FROM PUBLIC,lumen_app;
GRANT SELECT ON code_native_turns TO lumen_app;

CREATE TABLE code_native_task_inserts (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 created_xact xid8 NOT NULL
);
REVOKE ALL ON code_native_task_inserts FROM PUBLIC,lumen_app;
CREATE FUNCTION lumen_record_code_native_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 INSERT INTO code_native_task_inserts VALUES(NEW.id,pg_current_xact_id());
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_record_code_native_insert() FROM PUBLIC;
CREATE TRIGGER code_native_insert AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind='assistant' AND NEW.idempotency_key LIKE 'code-native:%')
EXECUTE FUNCTION lumen_record_code_native_insert();

CREATE FUNCTION lumen_code_native_contract(job tasks, entry code_library, mode_value text, session_value text)
RETURNS bytea LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind='assistant' AND (job).target='server'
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
REVOKE ALL ON FUNCTION lumen_code_native_contract(tasks,code_library,text,text) FROM PUBLIC;

CREATE FUNCTION lumen_lock_code_native_turn(identity uuid, executing boolean DEFAULT true) RETURNS boolean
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
 IF job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_native_contract(job,item,proof.mode,proof.session_id) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'code turn contract changed' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_code_native_turn(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_code_native_turn(uuid,boolean) TO lumen_app;

CREATE FUNCTION lumen_bind_code_native_turn(identity uuid, entry_value uuid, mode_value text,
 session_value text, device_value uuid, revision_value integer, csrf_value text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; item code_library; proof bytea;
BEGIN
 IF mode_value NOT IN ('plan','build') OR session_value !~ '^ses_[a-zA-Z0-9]+$' THEN
  RAISE EXCEPTION 'invalid code turn' USING ERRCODE='42501'; END IF;
 IF device_value IS NULL THEN
  IF revision_value IS NOT NULL OR csrf_value IS NULL OR NOT EXISTS(
   SELECT 1 FROM sessions WHERE user_id=lumen_uid() AND csrf=csrf_value
   AND device_id IS NULL AND expires>clock_timestamp() FOR SHARE) THEN
   RAISE EXCEPTION 'current browser authority required' USING ERRCODE='42501'; END IF;
 ELSE
  IF revision_value IS NULL OR revision_value<1 THEN
   RAISE EXCEPTION 'original device revision required' USING ERRCODE='42501'; END IF;
  PERFORM lumen_lock_code_workflow_device(device_value,revision_value);
  PERFORM lumen_lock_code_area(device_value,'artifacts');
 END IF;
 SELECT * INTO item FROM code_library WHERE id=entry_value AND owner_id=lumen_uid() FOR SHARE;
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 proof:=lumen_code_native_contract(job,item,mode_value,session_value);
 IF proof IS NULL OR job.tool_device_id IS DISTINCT FROM device_value
 OR job.state<>'queued' OR job.generation<>1 OR NOT EXISTS(
  SELECT 1 FROM code_native_task_inserts WHERE task_id=identity AND created_xact=pg_current_xact_id()) THEN
  RAISE EXCEPTION 'code turn must be created atomically' USING ERRCODE='42501'; END IF;
 INSERT INTO code_native_turns(task_id,entry_id,owner_id,entry_revision,entry_project_id,mode,session_id,
  device_id,permissions_revision,contract_hash)
 VALUES(identity,entry_value,lumen_uid(),item.revision,item.project_id,mode_value,session_value,
  device_value,revision_value,proof);
 RETURN lumen_lock_code_native_turn(identity);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_code_native_turn(uuid,uuid,text,text,uuid,integer,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_code_native_turn(uuid,uuid,text,text,uuid,integer,text) TO lumen_app;

-- A release must explicitly settle existing legacy data before this cut.
-- Never rewrite or discard it implicitly during normal application startup.
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM code_project_repos) OR EXISTS(SELECT 1 FROM code_project_runs)
 OR EXISTS(SELECT 1 FROM code_project_origins) OR EXISTS(SELECT 1 FROM code_project_run_inserts)
 OR EXISTS(SELECT 1 FROM code_library WHERE kind='code' AND definition ?| ARRAY['verification','directory','session_id'])
 OR EXISTS(SELECT 1 FROM code_app_drafts) OR EXISTS(SELECT 1 FROM code_app_assets)
 OR EXISTS(SELECT 1 FROM code_library WHERE kind='app' AND definition->>'runtime' IS DISTINCT FROM 'native') THEN
  RAISE EXCEPTION 'native Code cut requires approved legacy data retirement or import and verified backup';
 END IF;
END $$;
DROP FUNCTION lumen_bind_code_project_origin(uuid,uuid,integer,text);
DROP FUNCTION lumen_lock_code_project_task_origin(uuid);
DROP FUNCTION lumen_lock_code_project_origin(uuid);
DROP FUNCTION lumen_code_project_contract(code_project_runs,tasks,code_library);
DROP TRIGGER code_project_insert_origin ON code_project_runs;
DROP FUNCTION lumen_record_code_project_insert();
DROP TABLE code_project_origins,code_project_run_inserts,code_project_runs,code_project_repos;
DROP TABLE code_app_drafts,code_app_assets;
