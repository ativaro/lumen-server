CREATE OR REPLACE FUNCTION lumen_audio_contract(job tasks) RETURNS bytea
LANGUAGE sql STABLE SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN (job).kind IN ('transcription','speech','radio_script','meeting_summary')
 AND (job).target='server' AND NOT (job).tools_enabled AND (job).tool_device_id IS NOT NULL
 AND (job).parent_id IS NULL AND (job).conversation_id=(job).id
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND ((job).model IS NULL OR (job).kind IN ('meeting_summary','radio_script'))
 AND (job).persona_choice='' AND (job).request_hash ~ '^[a-f0-9]{64}$'
 AND ((job).kind='transcription')=((job).media_file IS NOT NULL)
 THEN sha256(convert_to((jsonb_build_array((job).actor_id,(job).workspace_id,(job).tool_device_id,
  (job).kind,(job).prompt,(job).request_hash,(job).idempotency_key,(job).media_file,
  (job).speech_language,(job).context_ids,(job).attachments)
  -- Keep existing default-model task proofs valid; bind every explicit model to its task.
  || CASE WHEN (job).model IS NULL THEN '[]'::jsonb ELSE jsonb_build_array((job).model) END)::text,'UTF8')) END
$$;
REVOKE ALL ON FUNCTION lumen_audio_contract(tasks) FROM PUBLIC;
