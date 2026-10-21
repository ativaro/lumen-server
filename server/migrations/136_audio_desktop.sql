ALTER TABLE desktop_app_logins DROP CONSTRAINT desktop_app_logins_app_check;
ALTER TABLE desktop_app_logins ADD CHECK(app IN ('notes','projects','code','compose','audio'));

CREATE OR REPLACE FUNCTION lumen_lock_desktop_session(device uuid, csrf_value text, expected_origin text, area text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE
 grant_revision integer;
 session_expiry timestamptz;
BEGIN
 SELECT d.permissions_revision INTO grant_revision
 FROM devices d JOIN users u ON u.id=d.user_id
 WHERE d.id=device AND d.user_id=lumen_uid() AND d.kind='desktop'
 AND NOT d.revoked AND u.active AND area IN ('notes','projects','code','translate','media')
 AND area=ANY(d.capabilities) FOR SHARE OF d,u;
 IF NOT FOUND THEN RAISE EXCEPTION 'desktop permission revoked' USING ERRCODE='42501'; END IF;

 SELECT s.expires INTO session_expiry
 FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
 WHERE a.device_id=device AND a.user_id=lumen_uid() AND a.consumed
 AND a.origin=expected_origin AND a.permissions_revision=grant_revision
 AND CASE a.app WHEN 'compose' THEN 'translate' WHEN 'audio' THEN 'media' ELSE a.app END=area
 AND s.user_id=a.user_id AND s.device_id=device AND s.csrf=csrf_value
 FOR SHARE OF a,s;
 IF NOT FOUND OR session_expiry<=clock_timestamp() THEN
  RAISE EXCEPTION 'desktop session expired or revoked' USING ERRCODE='42501';
 END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_desktop_session(uuid,text,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_desktop_session(uuid,text,text,text) TO lumen_app;


CREATE TABLE audio_desktop_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL, device_id uuid NOT NULL, permissions_revision integer NOT NULL,
 contract_hash bytea NOT NULL CHECK(octet_length(contract_hash)=32), recording jsonb
);
REVOKE ALL ON audio_desktop_tasks FROM PUBLIC,lumen_app;

DROP TRIGGER desktop_app_task_insert_provenance ON tasks;
CREATE TRIGGER desktop_app_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind IN ('text_transform','transcription','speech','radio_script','meeting_summary')
 AND NEW.target='server' AND NOT NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL)
EXECUTE FUNCTION lumen_record_desktop_task_insert();

CREATE FUNCTION lumen_audio_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind IN ('transcription','speech','radio_script','meeting_summary')
 AND (job).target='server' AND NOT (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice='' AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND ((job).kind='transcription')=((job).media_file IS NOT NULL)
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,(job).workspace_id,(job).tool_device_id,
  (job).kind,(job).prompt,(job).request_hash,(job).idempotency_key,(job).media_file,
  (job).speech_language,(job).context_ids,(job).attachments)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_audio_contract(tasks) FROM PUBLIC;

CREATE FUNCTION lumen_audio_recording(input files) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=public,pg_temp AS $$
 SELECT jsonb_build_array((input).id,(input).workspace_id,(input).purpose,(input).mime,(input).size,
  (input).sha256,(input).version,(input).storage_target,(input).storage_key)
$$;
REVOKE ALL ON FUNCTION lumen_audio_recording(files) FROM PUBLIC;

CREATE FUNCTION lumen_audio_device(device uuid, revision_value integer DEFAULT NULL) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE actual integer;
BEGIN
 PERFORM lumen_lock_desktop_device(device,'media');
 SELECT permissions_revision INTO actual FROM devices WHERE id=device AND user_id=lumen_uid();
 IF revision_value IS NOT NULL AND actual IS DISTINCT FROM revision_value THEN
  RAISE EXCEPTION 'audio device grants changed' USING ERRCODE='42501';
 END IF;
 RETURN actual;
END $$;
REVOKE ALL ON FUNCTION lumen_audio_device(uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_audio_device(uuid,integer) TO lumen_app;

CREATE FUNCTION lumen_audio_task(identity uuid, original_authority boolean DEFAULT true) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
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
  IF NOT FOUND OR lumen_role(source.workspace_id) IS NULL
  OR lumen_audio_recording(source) IS DISTINCT FROM proof.recording THEN
   RAISE EXCEPTION 'audio recording changed' USING ERRCODE='42501';
  END IF;
 END IF;
 PERFORM 1 FROM audio_desktop_tasks WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'audio task binding changed' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM workspaces WHERE id=job.workspace_id AND owner_id=lumen_uid() AND private FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'audio destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM memberships WHERE workspace_id=job.workspace_id AND user_id=lumen_uid() AND role IN ('manager','editor') FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'audio destination revoked' USING ERRCODE='42501'; END IF;
 IF original_authority THEN PERFORM lumen_audio_device(proof.device_id,proof.permissions_revision); END IF;
 RETURN proof.permissions_revision;
END $$;
REVOKE ALL ON FUNCTION lumen_audio_task(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_audio_task(uuid,boolean) TO lumen_app;

CREATE FUNCTION lumen_bind_audio_task(identity uuid, device_value uuid, revision_value integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
DECLARE job tasks; source files;
BEGIN
 PERFORM lumen_audio_device(device_value,revision_value);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR UPDATE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM device_value OR job.state<>'queued'
 OR job.generation<>1 OR lumen_audio_contract(job) IS NULL OR NOT EXISTS
 (SELECT 1 FROM desktop_app_task_inserts WHERE task_id=identity AND created_xact=pg_current_xact_id()) THEN
  RAISE EXCEPTION 'audio task must be created atomically' USING ERRCODE='42501';
 END IF;
 IF job.media_file IS NOT NULL THEN
  SELECT * INTO source FROM files WHERE id=job.media_file AND current AND NOT trashed AND purpose='user' FOR SHARE;
  IF NOT FOUND OR lumen_role(source.workspace_id) IS NULL THEN
   RAISE EXCEPTION 'audio recording unavailable' USING ERRCODE='42501';
  END IF;
 END IF;
 INSERT INTO audio_desktop_tasks(task_id,user_id,device_id,permissions_revision,contract_hash,recording)
 VALUES(identity,lumen_uid(),device_value,revision_value,lumen_audio_contract(job),
  CASE WHEN job.media_file IS NOT NULL THEN lumen_audio_recording(source) END);
 PERFORM lumen_audio_task(identity);
END $$;
REVOKE ALL ON FUNCTION lumen_bind_audio_task(uuid,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_bind_audio_task(uuid,uuid,integer) TO lumen_app;

-- Account-owned metadata only. Text/context payloads use the budgeted app_data store.
CREATE TABLE audio_records (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 mode text NOT NULL CHECK(mode IN ('meeting','radio')),
 revision integer NOT NULL DEFAULT 1 CHECK(revision>0),
 payload_revision integer NOT NULL CHECK(payload_revision>0),
 payload_id uuid NOT NULL REFERENCES files(id),
 creation_hash text NOT NULL CHECK(creation_hash ~ '^[a-f0-9]{64}$'),
 archived boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE audio_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY audio_records_owner ON audio_records USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON audio_records TO lumen_app;
CREATE INDEX audio_records_owner_updated ON audio_records(user_id,archived,updated DESC);
