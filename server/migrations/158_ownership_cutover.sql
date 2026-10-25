-- CUTOVER ONLY: stop/drain every API, scheduler and worker before 158+159.
-- Both files must run in the same migration transaction. No dual-write interval.
-- Export the old scope/row map and a restorable database backup BEFORE this cut.
-- The temporary map below is transaction-local migration evidence, not a product entity.
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM workspaces WHERE private GROUP BY owner_id HAVING count(*)<>1)
 OR EXISTS(SELECT 1 FROM workspaces w WHERE NOT EXISTS(
   SELECT 1 FROM memberships m WHERE m.workspace_id=w.id AND m.user_id=w.owner_id AND m.role='manager'))
 OR EXISTS(SELECT 1 FROM memberships m JOIN workspaces w ON w.id=m.workspace_id
   WHERE w.private AND (m.user_id<>w.owner_id OR m.role<>'manager'))
 OR EXISTS(SELECT 1 FROM workspaces w LEFT JOIN project_collections p ON p.legacy_scope=w.id
   WHERE NOT w.private AND (p.id IS NULL OR p.owner_id<>w.owner_id))
 OR EXISTS(SELECT 1 FROM workspaces w JOIN project_collections p ON p.legacy_scope=w.id
   JOIN memberships m ON m.workspace_id=w.id WHERE NOT w.private
   AND NOT EXISTS(SELECT 1 FROM project_collection_members n
    WHERE n.project_id=p.id AND n.user_id=m.user_id AND n.role=m.role))
 OR EXISTS(SELECT 1 FROM workspaces w JOIN project_collections p ON p.legacy_scope=w.id
   JOIN project_collection_members n ON n.project_id=p.id WHERE NOT w.private
   AND NOT EXISTS(SELECT 1 FROM memberships m
    WHERE m.workspace_id=w.id AND m.user_id=n.user_id AND m.role=n.role)) THEN
  RAISE EXCEPTION 'ownership cut requires exact owner/project/membership parity';
 END IF;
END $$;
CREATE TEMP TABLE lumen_owner_cut_map ON COMMIT DROP AS
 SELECT w.id,ROW(w.owner_id,CASE WHEN w.private THEN NULL ELSE p.id END)::lumen_data_owner AS data_owner
 FROM workspaces w LEFT JOIN project_collections p ON p.legacy_scope=w.id;
ALTER TABLE pg_temp.lumen_owner_cut_map ADD PRIMARY KEY(id);
CREATE TEMP TABLE lumen_owner_cut_counts(table_name text PRIMARY KEY,row_count bigint NOT NULL) ON COMMIT DROP;
-- Verify old preimages before adding columns to the all-column PDF snapshots.
-- Expired producer sessions are irrelevant here; runtime still checks today's reader.
CREATE TEMP TABLE lumen_legacy_receipt_tasks ON COMMIT DROP AS
 SELECT t.id,t.workspace_id FROM tasks t WHERE
 EXISTS(SELECT 1 FROM desktop_app_tasks p WHERE p.task_id=t.id AND p.user_id=t.actor_id
  AND p.device_id=t.tool_device_id AND p.contract_hash=lumen_desktop_text_contract(t))
 OR EXISTS(SELECT 1 FROM code_plan_tasks p WHERE p.task_id=t.id AND p.user_id=t.actor_id
  AND p.device_id=t.tool_device_id AND p.contract_hash=lumen_desktop_text_contract(t))
 OR EXISTS(SELECT 1 FROM code_tool_tasks p WHERE p.task_id=t.id AND p.user_id=t.actor_id
  AND p.device_id=t.tool_device_id AND p.contract_hash=lumen_code_tool_contract(t))
 OR EXISTS(SELECT 1 FROM code_project_origins p JOIN code_project_runs r ON r.id=p.run_id
  JOIN code_library e ON e.id=r.entry_id WHERE p.task_id=t.id AND r.task_id=t.id
  AND p.owner_id=t.actor_id AND p.device_id IS NOT DISTINCT FROM t.tool_device_id
  AND p.contract_hash=lumen_code_project_contract(r,t,e))
 OR EXISTS(SELECT 1 FROM project_app_tasks p WHERE p.task_id=t.id AND p.user_id=t.actor_id
  AND p.device_id=t.tool_device_id AND p.contract_hash=lumen_project_chat_contract(t))
 OR EXISTS(SELECT 1 FROM audio_desktop_tasks p LEFT JOIN files f ON f.id=t.media_file
  WHERE p.task_id=t.id AND p.user_id=t.actor_id AND p.device_id=t.tool_device_id
  AND p.contract_hash=lumen_audio_contract(t)
  AND p.recording IS NOT DISTINCT FROM CASE WHEN t.media_file IS NOT NULL THEN lumen_audio_recording(f) END)
 OR EXISTS(SELECT 1 FROM compose_pdf_jobs p JOIN files f ON f.id=p.input_id
  WHERE p.task_id=t.id AND p.user_id=t.actor_id AND p.device_id IS NOT DISTINCT FROM t.tool_device_id
  AND p.source=to_jsonb(f) AND p.contract_hash=lumen_compose_pdf_contract(t,f,p.options))
 OR (NOT EXISTS(SELECT 1 FROM desktop_app_tasks p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM code_plan_tasks p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM code_tool_tasks p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM code_project_origins p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM project_app_tasks p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM audio_desktop_tasks p WHERE p.task_id=t.id)
  AND NOT EXISTS(SELECT 1 FROM compose_pdf_jobs p WHERE p.task_id=t.id));
-- Keep the old note-create preimage and its direct owner; never rewrite a fingerprint.
ALTER TABLE note_receipts ADD COLUMN legacy_create_owner uuid,
 ADD COLUMN legacy_create_data_owner lumen_data_owner;
UPDATE note_receipts r SET legacy_create_owner=d.workspace_id,legacy_create_data_owner=m.data_owner
 FROM documents d JOIN pg_temp.lumen_owner_cut_map m ON m.id=d.workspace_id
 WHERE d.id=r.document_id;
CREATE FUNCTION public.lumen_keep_note_receipt_owner() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.legacy_create_owner IS NOT NULL
   OR NEW.legacy_create_data_owner IS DISTINCT FROM NULL::public.lumen_data_owner THEN
   RAISE EXCEPTION 'legacy note receipt provenance cannot be inserted' USING ERRCODE='42501';
  END IF;
 ELSIF ROW(NEW.legacy_create_owner,NEW.legacy_create_data_owner)
  IS DISTINCT FROM ROW(OLD.legacy_create_owner,OLD.legacy_create_data_owner) THEN
  RAISE EXCEPTION 'legacy note receipt provenance is immutable' USING ERRCODE='42501';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.lumen_keep_note_receipt_owner() FROM PUBLIC;
CREATE TRIGGER keep_note_receipt_owner BEFORE INSERT OR UPDATE ON note_receipts
 FOR EACH ROW EXECUTE FUNCTION public.lumen_keep_note_receipt_owner();
-- Audio may reference a recording outside the task's personal destination.
ALTER TABLE audio_desktop_tasks ADD COLUMN legacy_recording_data_owner lumen_data_owner;
UPDATE audio_desktop_tasks p SET legacy_recording_data_owner=m.data_owner
 FROM tasks t JOIN pg_temp.lumen_legacy_receipt_tasks kept ON kept.id=t.id
 JOIN files f ON f.id=t.media_file JOIN pg_temp.lumen_owner_cut_map m ON m.id=f.workspace_id
 WHERE p.task_id=t.id AND p.recording=lumen_audio_recording(f);
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'assistant_tool_calls',count(*) FROM assistant_tool_calls;
ALTER TABLE assistant_tool_calls ADD COLUMN data_owner lumen_data_owner;
UPDATE assistant_tool_calls target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE assistant_tool_calls
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT assistant_tool_calls_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT assistant_tool_calls_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE assistant_tool_calls ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'calendar_accounts',count(*) FROM calendar_accounts;
ALTER TABLE calendar_accounts ADD COLUMN data_owner lumen_data_owner;
UPDATE calendar_accounts target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE calendar_accounts
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT calendar_accounts_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT calendar_accounts_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE calendar_accounts ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'calendar_proposals',count(*) FROM calendar_proposals;
ALTER TABLE calendar_proposals ADD COLUMN data_owner lumen_data_owner;
UPDATE calendar_proposals target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE calendar_proposals
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT calendar_proposals_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT calendar_proposals_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE calendar_proposals ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'documents',count(*) FROM documents;
ALTER TABLE documents ADD COLUMN data_owner lumen_data_owner;
UPDATE documents target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE documents
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT documents_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT documents_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE documents ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'drive_uploads',count(*) FROM drive_uploads;
ALTER TABLE drive_uploads ADD COLUMN data_owner lumen_data_owner;
UPDATE drive_uploads target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE drive_uploads
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT drive_uploads_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT drive_uploads_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE drive_uploads ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'events',count(*) FROM events;
ALTER TABLE events ADD COLUMN data_owner lumen_data_owner;
UPDATE events target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE events
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT events_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT events_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE events ADD CONSTRAINT event_owner_present CHECK(
 (data_owner IS NOT DISTINCT FROM NULL::lumen_data_owner) OR owner_user_id IS NOT NULL);
ALTER TABLE events ADD CONSTRAINT event_owner_destination CHECK(
 (data_owner IS NOT DISTINCT FROM NULL::lumen_data_owner) <> (project_id IS NULL));
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'file_favorites',count(*) FROM file_favorites;
ALTER TABLE file_favorites ADD COLUMN data_owner lumen_data_owner;
UPDATE file_favorites target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE file_favorites
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT file_favorites_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT file_favorites_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE file_favorites ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'file_folders',count(*) FROM file_folders;
ALTER TABLE file_folders ADD COLUMN data_owner lumen_data_owner;
UPDATE file_folders target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE file_folders
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT file_folders_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT file_folders_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE file_folders ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'files',count(*) FROM files;
ALTER TABLE files ADD COLUMN data_owner lumen_data_owner;
UPDATE files target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE files
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT files_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT files_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE files ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'handoffs',count(*) FROM handoffs;
ALTER TABLE handoffs ADD COLUMN data_owner lumen_data_owner;
UPDATE handoffs target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE handoffs
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT handoffs_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT handoffs_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE handoffs ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'household',count(*) FROM household;
ALTER TABLE household ADD COLUMN data_owner lumen_data_owner;
UPDATE household target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE household
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT household_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT household_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE household ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'knowledge_permissions',count(*) FROM knowledge_permissions;
ALTER TABLE knowledge_permissions ADD COLUMN data_owner lumen_data_owner;
UPDATE knowledge_permissions target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE knowledge_permissions
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT knowledge_permissions_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT knowledge_permissions_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE knowledge_permissions ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'mail_accounts',count(*) FROM mail_accounts;
ALTER TABLE mail_accounts ADD COLUMN data_owner lumen_data_owner;
UPDATE mail_accounts target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE mail_accounts
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT mail_accounts_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT mail_accounts_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE mail_accounts ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'mail_drafts',count(*) FROM mail_drafts;
ALTER TABLE mail_drafts ADD COLUMN data_owner lumen_data_owner;
UPDATE mail_drafts target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE mail_drafts
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT mail_drafts_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT mail_drafts_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE mail_drafts ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'memory_forgotten',count(*) FROM memory_forgotten;
ALTER TABLE memory_forgotten ADD COLUMN data_owner lumen_data_owner;
UPDATE memory_forgotten target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE memory_forgotten
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT memory_forgotten_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT memory_forgotten_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE memory_forgotten ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'note_collections',count(*) FROM note_collections;
ALTER TABLE note_collections ADD COLUMN data_owner lumen_data_owner;
UPDATE note_collections target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE note_collections
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT note_collections_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT note_collections_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE note_collections ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'notifications',count(*) FROM notifications;
ALTER TABLE notifications ADD COLUMN data_owner lumen_data_owner;
UPDATE notifications target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE notifications
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT notifications_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT notifications_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE notifications ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_album_items',count(*) FROM photo_album_items;
ALTER TABLE photo_album_items ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_album_items target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_album_items
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_album_items_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_album_items_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_album_items ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_albums',count(*) FROM photo_albums;
ALTER TABLE photo_albums ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_albums target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_albums
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_albums_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_albums_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_albums ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_analysis',count(*) FROM photo_analysis;
ALTER TABLE photo_analysis ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_analysis target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_analysis
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_analysis_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_analysis_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_analysis ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_faces',count(*) FROM photo_faces;
ALTER TABLE photo_faces ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_faces target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_faces
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_faces_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_faces_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_faces ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_import_items',count(*) FROM photo_import_items;
ALTER TABLE photo_import_items ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_import_items target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_import_items
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_import_items_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_import_items_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_import_items ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_imports',count(*) FROM photo_imports;
ALTER TABLE photo_imports ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_imports target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_imports
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_imports_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_imports_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_imports ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_labels',count(*) FROM photo_labels;
ALTER TABLE photo_labels ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_labels target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_labels
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_labels_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_labels_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_labels ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_libraries',count(*) FROM photo_libraries;
ALTER TABLE photo_libraries ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_libraries target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_libraries
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_libraries_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_libraries_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_libraries ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_locks',count(*) FROM photo_locks;
ALTER TABLE photo_locks ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_locks target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_locks
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_locks_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_locks_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_locks ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_people',count(*) FROM photo_people;
ALTER TABLE photo_people ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_people target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_people
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_people_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_people_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_people ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photo_variants',count(*) FROM photo_variants;
ALTER TABLE photo_variants ADD COLUMN data_owner lumen_data_owner;
UPDATE photo_variants target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photo_variants
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photo_variants_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photo_variants_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photo_variants ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'photos',count(*) FROM photos;
ALTER TABLE photos ADD COLUMN data_owner lumen_data_owner;
UPDATE photos target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE photos
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT photos_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT photos_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE photos ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'project_web_links',count(*) FROM project_web_links;
ALTER TABLE project_web_links ADD COLUMN data_owner lumen_data_owner;
UPDATE project_web_links target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE project_web_links
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT project_web_links_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT project_web_links_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE project_web_links ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'proposals',count(*) FROM proposals;
ALTER TABLE proposals ADD COLUMN data_owner lumen_data_owner;
UPDATE proposals target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE proposals
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT proposals_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT proposals_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE proposals ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'reader_marks',count(*) FROM reader_marks;
ALTER TABLE reader_marks ADD COLUMN data_owner lumen_data_owner;
UPDATE reader_marks target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE reader_marks
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT reader_marks_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT reader_marks_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE reader_marks ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'routine_findings',count(*) FROM routine_findings;
ALTER TABLE routine_findings ADD COLUMN data_owner lumen_data_owner;
UPDATE routine_findings target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE routine_findings
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT routine_findings_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT routine_findings_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE routine_findings ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'routines',count(*) FROM routines;
ALTER TABLE routines ADD COLUMN data_owner lumen_data_owner;
UPDATE routines target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE routines
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT routines_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT routines_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE routines ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'service_access',count(*) FROM service_access;
ALTER TABLE service_access ADD COLUMN data_owner lumen_data_owner;
UPDATE service_access target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE service_access
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT service_access_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT service_access_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE service_access ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'service_calls',count(*) FROM service_calls;
ALTER TABLE service_calls ADD COLUMN data_owner lumen_data_owner;
UPDATE service_calls target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE service_calls
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT service_calls_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT service_calls_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE service_calls ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'sources',count(*) FROM sources;
ALTER TABLE sources ADD COLUMN data_owner lumen_data_owner;
UPDATE sources target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE sources
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT sources_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT sources_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE sources ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
INSERT INTO pg_temp.lumen_owner_cut_counts SELECT 'tasks',count(*) FROM tasks;
ALTER TABLE tasks ADD COLUMN data_owner lumen_data_owner;
UPDATE tasks target SET data_owner=source.data_owner FROM pg_temp.lumen_owner_cut_map source
 WHERE target.workspace_id=source.id;
ALTER TABLE tasks
 ADD COLUMN owner_user_id uuid GENERATED ALWAYS AS ((data_owner).user_id) STORED,
 ADD COLUMN owner_project_id uuid GENERATED ALWAYS AS ((data_owner).project_id) STORED,
 ADD CONSTRAINT tasks_owner_user FOREIGN KEY(owner_user_id) REFERENCES users(id),
 ADD CONSTRAINT tasks_owner_project FOREIGN KEY(owner_user_id,owner_project_id) REFERENCES project_collections(owner_id,id);
ALTER TABLE tasks ALTER COLUMN data_owner SET NOT NULL, ALTER COLUMN owner_user_id SET NOT NULL;
-- This UUID is immutable receipt provenance, never a destination or an ACL.
ALTER TABLE tasks ADD COLUMN legacy_receipt_owner uuid;
UPDATE tasks t SET legacy_receipt_owner=kept.workspace_id
 FROM pg_temp.lumen_legacy_receipt_tasks kept WHERE kept.id=t.id;
CREATE FUNCTION public.lumen_keep_receipt_owner() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.legacy_receipt_owner IS NOT NULL THEN
   RAISE EXCEPTION 'legacy receipt provenance cannot be inserted' USING ERRCODE='42501';
  END IF;
 ELSIF NEW.legacy_receipt_owner IS DISTINCT FROM OLD.legacy_receipt_owner
 OR (OLD.legacy_receipt_owner IS NOT NULL AND NEW.data_owner IS DISTINCT FROM OLD.data_owner) THEN
  RAISE EXCEPTION 'legacy receipt provenance and owner are immutable' USING ERRCODE='42501';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.lumen_keep_receipt_owner() FROM PUBLIC;
CREATE TRIGGER keep_receipt_owner BEFORE INSERT OR UPDATE ON tasks
 FOR EACH ROW EXECUTE FUNCTION public.lumen_keep_receipt_owner();
ALTER TABLE file_folders ADD CONSTRAINT folder_owner_identity UNIQUE (id, data_owner);
ALTER TABLE photo_albums ADD CONSTRAINT photo_albums_id_owner_id_key UNIQUE (id, data_owner);
ALTER TABLE photo_imports ADD CONSTRAINT photo_imports_id_owner_id_key UNIQUE (id, data_owner);
ALTER TABLE photo_people ADD CONSTRAINT photo_people_id_owner_id_key UNIQUE (id, data_owner);
ALTER TABLE sources ADD CONSTRAINT sources_owner_id_root_key_key UNIQUE (data_owner, root_key);
CREATE INDEX documents_collection_owner_cut ON public.documents USING btree (data_owner, collection) WHERE ((kind = 'note'::text) AND (NOT deleted));
CREATE INDEX documents_workspace_owner_cut ON public.documents USING btree (data_owner, updated DESC);
CREATE INDEX drive_uploads_workspace_owner_cut ON public.drive_uploads USING btree (data_owner) WHERE (NOT completed);
CREATE INDEX events_workspace_owner_cut ON public.events USING btree (data_owner, id);
CREATE UNIQUE INDEX folder_sibling_name_owner_cut ON public.file_folders USING btree (data_owner, parent_id, name) NULLS NOT DISTINCT WHERE (NOT trashed);
CREATE INDEX drive_shared_folder_files_owner_cut ON public.files USING btree (folder_id, data_owner) WHERE (purpose = 'user'::text);
CREATE UNIQUE INDEX files_current_name_owner_cut ON public.files USING btree (data_owner, COALESCE(folder_id, '00000000-0000-0000-0000-000000000000'::uuid), name) WHERE (current AND (NOT trashed) AND (purpose = 'user'::text));
CREATE INDEX files_photo_feed_owner_cut ON public.files USING btree (data_owner, created DESC, id DESC) WHERE (current AND (NOT trashed) AND (purpose = 'user'::text) AND (mime = ANY (ARRAY['image/jpeg'::text, 'image/png'::text])));
CREATE UNIQUE INDEX files_photo_workspace_owner_cut ON public.files USING btree (id, data_owner);
CREATE INDEX files_workspace_purpose_owner_cut ON public.files USING btree (data_owner, purpose);
CREATE INDEX household_due_owner_cut ON public.household USING btree (data_owner, due) WHERE (NOT archived);
CREATE INDEX photo_albums_feed_owner_cut ON public.photo_albums USING btree (data_owner, created DESC, id DESC);
CREATE INDEX photo_faces_people_owner_cut ON public.photo_faces USING btree (data_owner, person_id, file_id);
CREATE INDEX tasks_workspace_owner_cut ON public.tasks USING btree (data_owner, created DESC);
CREATE UNIQUE INDEX knowledge_permissions_owner_cut ON knowledge_permissions(data_owner,collection);
CREATE UNIQUE INDEX memory_forgotten_owner_cut ON memory_forgotten(data_owner,digest);
CREATE UNIQUE INDEX note_collections_owner_cut ON note_collections(data_owner,name);
CREATE UNIQUE INDEX photo_libraries_owner_cut ON photo_libraries(data_owner);
ALTER TABLE file_folders ADD CONSTRAINT folder_parent_owner FOREIGN KEY (parent_id, data_owner) REFERENCES file_folders(id, data_owner);
ALTER TABLE photo_album_items ADD CONSTRAINT photo_album_items_source_id_owner_id_fkey FOREIGN KEY (source_id, data_owner) REFERENCES files(id, data_owner);
ALTER TABLE photo_analysis ADD CONSTRAINT photo_analysis_file_id_owner_id_fkey FOREIGN KEY (file_id, data_owner) REFERENCES files(id, data_owner) ON DELETE CASCADE;
ALTER TABLE photo_faces ADD CONSTRAINT photo_faces_file_id_owner_id_fkey FOREIGN KEY (file_id, data_owner) REFERENCES files(id, data_owner) ON DELETE CASCADE;
ALTER TABLE photo_faces ADD CONSTRAINT photo_faces_person_id_owner_id_fkey FOREIGN KEY (person_id, data_owner) REFERENCES photo_people(id, data_owner);
ALTER TABLE photo_import_items ADD CONSTRAINT photo_import_items_file_id_owner_id_fkey FOREIGN KEY (file_id, data_owner) REFERENCES files(id, data_owner);
ALTER TABLE photo_import_items ADD CONSTRAINT photo_import_items_import_id_owner_id_fkey FOREIGN KEY (import_id, data_owner) REFERENCES photo_imports(id, data_owner) ON DELETE CASCADE;
ALTER TABLE photo_labels ADD CONSTRAINT photo_labels_family_owner_id_fkey FOREIGN KEY (family, data_owner) REFERENCES files(id, data_owner) ON DELETE CASCADE;
ALTER TABLE photo_libraries ADD CONSTRAINT photo_libraries_folder_id_owner_id_fkey FOREIGN KEY (folder_id, data_owner) REFERENCES file_folders(id, data_owner);
ALTER TABLE photo_variants ADD CONSTRAINT photo_variants_file_id_owner_id_fkey FOREIGN KEY (file_id, data_owner) REFERENCES files(id, data_owner) ON DELETE CASCADE;
ALTER TABLE photos ADD CONSTRAINT photos_file_id_owner_id_fkey FOREIGN KEY (file_id, data_owner) REFERENCES files(id, data_owner);
ALTER TABLE photos ADD CONSTRAINT photos_preview_id_owner_id_fkey FOREIGN KEY (preview_id, data_owner) REFERENCES files(id, data_owner);
ALTER TABLE photos ADD CONSTRAINT photos_thumbnail_id_owner_id_fkey FOREIGN KEY (thumbnail_id, data_owner) REFERENCES files(id, data_owner);
ALTER TABLE files ADD CONSTRAINT files_folder_owner FOREIGN KEY(folder_id,data_owner) REFERENCES file_folders(id,data_owner);
DROP POLICY assistant_tool_read ON assistant_tool_calls;
DROP POLICY assistant_tool_write ON assistant_tool_calls;
DROP POLICY audio_records_owner ON audio_records;
DROP POLICY calendar_owner ON calendar_accounts;
DROP POLICY calendar_proposal_owner ON calendar_proposals;
DROP POLICY code_app_assets_private ON code_app_assets;
DROP POLICY code_app_drafts_private ON code_app_drafts;
DROP POLICY code_block_runs_private ON code_block_runs;
DROP POLICY code_block_triggers_private ON code_block_triggers;
DROP POLICY own_receipts ON code_flow_receipts;
DROP POLICY code_library_private ON code_library;
DROP POLICY code_version_owner ON code_library_versions;
DROP POLICY code_repo_private ON code_project_repos;
DROP POLICY code_run_insert ON code_project_runs;
DROP POLICY code_run_read ON code_project_runs;
DROP POLICY code_run_update ON code_project_runs;
DROP POLICY code_service_events_owner ON code_service_events;
DROP POLICY code_service_inputs_owner ON code_service_inputs;
DROP POLICY documents_insert ON documents;
DROP POLICY documents_read ON documents;
DROP POLICY documents_update ON documents;
DROP POLICY own_drive_binding_receipts ON drive_binding_receipts;
DROP POLICY share_read ON drive_shares;
DROP POLICY share_write ON drive_shares;
DROP POLICY drive_edit_events ON events;
DROP POLICY drive_shared_events ON events;
DROP POLICY events_insert ON events;
DROP POLICY events_read ON events;
DROP POLICY project_events_insert ON events;
DROP POLICY project_events_read ON events;
DROP POLICY drive_shared_favorites ON file_favorites;
DROP POLICY own_rows ON file_favorites;
DROP POLICY drive_add_folders ON file_folders;
DROP POLICY drive_edit_folders ON file_folders;
DROP POLICY drive_shared_folders ON file_folders;
DROP POLICY read_rows ON file_folders;
DROP POLICY write_rows ON file_folders;
DROP POLICY drive_add_files ON files;
DROP POLICY drive_edit_files ON files;
DROP POLICY drive_shared_files ON files;
DROP POLICY read_rows ON files;
DROP POLICY write_rows ON files;
DROP POLICY handoff_read ON handoffs;
DROP POLICY handoff_write ON handoffs;
DROP POLICY household_read ON household;
DROP POLICY household_write ON household;
DROP POLICY inbox_task_owner ON inbox_tasks;
DROP POLICY own_installation_setup ON installation_setup;
DROP POLICY knowledge_permissions_read ON knowledge_permissions;
DROP POLICY knowledge_permissions_write ON knowledge_permissions;
DROP POLICY mail_owner ON mail_accounts;
DROP POLICY mail_draft_owner ON mail_drafts;
DROP POLICY memory_forgotten_access ON memory_forgotten;
DROP POLICY own_memory_operations ON memory_operations;
DROP POLICY own_memory_preferences ON memory_preferences;
DROP POLICY mobile_push_owner ON mobile_push_tokens;
DROP POLICY collections_delete ON note_collections;
DROP POLICY collections_insert ON note_collections;
DROP POLICY collections_read ON note_collections;
DROP POLICY own_receipts ON note_receipts;
DROP POLICY note_versions_read ON note_versions;
DROP POLICY own_notification_preferences ON notification_preferences;
DROP POLICY own_notifications ON notifications;
DROP POLICY outbox_owner ON outbox;
DROP POLICY own_persona ON persona_preferences;
DROP POLICY delete_rows ON photo_album_items;
DROP POLICY insert_rows ON photo_album_items;
DROP POLICY read_rows ON photo_album_items;
DROP POLICY read_rows ON photo_albums;
DROP POLICY write_rows ON photo_albums;
DROP POLICY read_rows ON photo_analysis;
DROP POLICY write_rows ON photo_analysis;
DROP POLICY read_rows ON photo_faces;
DROP POLICY write_rows ON photo_faces;
DROP POLICY read_rows ON photo_import_items;
DROP POLICY write_rows ON photo_import_items;
DROP POLICY read_rows ON photo_imports;
DROP POLICY write_rows ON photo_imports;
DROP POLICY read_rows ON photo_labels;
DROP POLICY write_rows ON photo_labels;
DROP POLICY read_rows ON photo_libraries;
DROP POLICY write_rows ON photo_libraries;
DROP POLICY own_rows ON photo_locked_assets;
DROP POLICY own_rows ON photo_locks;
DROP POLICY read_rows ON photo_people;
DROP POLICY write_rows ON photo_people;
DROP POLICY read_rows ON photo_variants;
DROP POLICY write_rows ON photo_variants;
DROP POLICY read_rows ON photos;
DROP POLICY write_rows ON photos;
DROP POLICY readable ON project_chat_contexts;
DROP POLICY writable ON project_chat_contexts;
DROP POLICY collection_link_read ON project_collection_links;
DROP POLICY collection_link_write ON project_collection_links;
DROP POLICY collection_member_read ON project_collection_members;
DROP POLICY collection_member_write ON project_collection_members;
DROP POLICY collection_insert ON project_collections;
DROP POLICY collection_read ON project_collections;
DROP POLICY collection_update ON project_collections;
DROP POLICY project_items_insert ON project_items;
DROP POLICY project_items_read ON project_items;
DROP POLICY project_items_update ON project_items;
DROP POLICY project_runs_insert ON project_runs;
DROP POLICY project_runs_read ON project_runs;
DROP POLICY project_task_actions_own ON project_task_actions;
DROP POLICY project_task_reminders_own ON project_task_reminders;
DROP POLICY source_read ON project_web_links;
DROP POLICY source_write ON project_web_links;
DROP POLICY proposals_read ON proposals;
DROP POLICY proposals_write ON proposals;
DROP POLICY mark_read ON reader_marks;
DROP POLICY mark_write ON reader_marks;
DROP POLICY own_findings ON routine_findings;
DROP POLICY own_routines ON routines;
DROP POLICY project_routines_read ON routines;
DROP POLICY project_routines_update ON routines;
DROP POLICY service_owner ON service_access;
DROP POLICY service_call_owner ON service_calls;
DROP POLICY shared_version_delete ON shared_vault_versions;
DROP POLICY shared_version_insert ON shared_vault_versions;
DROP POLICY shared_version_read ON shared_vault_versions;
DROP POLICY shared_version_update ON shared_vault_versions;
DROP POLICY shared_change ON shared_vaults;
DROP POLICY shared_create ON shared_vaults;
DROP POLICY shared_read ON shared_vaults;
DROP POLICY source_read ON sources;
DROP POLICY source_write ON sources;
DROP POLICY own_sync_preferences ON sync_preferences;
DROP POLICY read_rows ON tasks;
DROP POLICY write_rows ON tasks;
DROP POLICY own_catalogue ON vault_catalogues;
DROP POLICY member_read ON vault_members;
DROP POLICY member_write ON vault_members;
DROP POLICY vault_unlock_owner ON vault_unlock_requests;
DROP POLICY own_vault_use ON vault_use_requests;
DROP POLICY vault_owner ON vault_versions;
DROP FUNCTION lumen_drive_file_write(uuid,uuid);
DROP FUNCTION lumen_drive_folder_write(uuid,uuid);
DROP FUNCTION lumen_drive_migration_busy(uuid,uuid[]);
DROP FUNCTION lumen_drive_migration_moved(uuid);
DROP FUNCTION lumen_drive_migration_upload(uuid,uuid);
DROP FUNCTION lumen_drive_shared_folders(boolean);
DROP FUNCTION lumen_photo_contains(uuid,uuid);

CREATE OR REPLACE FUNCTION public.lumen_drive_shared_folders(writable boolean DEFAULT false)
 RETURNS TABLE(id uuid, data_owner lumen_data_owner)
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 WITH RECURSIVE tree AS (
  SELECT f.id,f.data_owner,ARRAY[f.id] AS path FROM drive_shares s
  JOIN file_folders f ON s.resource_kind='folder' AND f.id=s.resource_id
  AND (f.data_owner).user_id=s.owner_id
  WHERE s.recipient_id=lumen_uid() AND (NOT writable OR s.role='editor') AND (writable OR NOT f.trashed)
  UNION ALL
  SELECT f.id,f.data_owner,t.path||f.id FROM file_folders f
  JOIN tree t ON f.parent_id=t.id AND f.data_owner=t.data_owner
  WHERE (writable OR NOT f.trashed) AND cardinality(t.path)<32 AND NOT f.id=ANY(t.path)
 ) SELECT DISTINCT t.id,t.data_owner FROM tree t
$function$;
REVOKE ALL ON FUNCTION lumen_drive_shared_folders(boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_shared_folders(boolean) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_drive_shared_families(writable boolean DEFAULT false)
 RETURNS TABLE(family uuid)
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 WITH incoming AS MATERIALIZED (SELECT * FROM drive_shares WHERE recipient_id=lumen_uid() AND (NOT writable OR role='editor')),
 folders AS MATERIALIZED (SELECT * FROM lumen_drive_shared_folders(writable))
 SELECT f.family FROM incoming s JOIN files f ON s.resource_kind='file' AND s.resource_id=f.family
 AND (f.data_owner).user_id=s.owner_id
 WHERE (writable OR f.current) AND f.purpose='user' AND (writable OR NOT f.trashed)
 UNION
 SELECT f.family FROM folders d JOIN files f ON f.folder_id=d.id AND f.data_owner=d.data_owner
 WHERE (writable OR f.current) AND f.purpose='user' AND (writable OR NOT f.trashed)
$function$;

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
 THEN sha256(convert_to((jsonb_build_array((job).actor_id,COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),(job).tool_device_id,
  (job).kind,(job).prompt,(job).request_hash,(job).idempotency_key,(job).media_file,
  (job).speech_language,(job).context_ids,(job).attachments)
  -- Keep existing default-model task proofs valid; bind every explicit model to its task.
  || CASE WHEN (job).model IS NULL THEN '[]'::jsonb ELSE jsonb_build_array((job).model) END)::text,'UTF8')) END
$function$;

CREATE OR REPLACE FUNCTION public.lumen_audio_recording(input files)
 RETURNS jsonb
 LANGUAGE sql
 IMMUTABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT jsonb_build_array((input).id,lumen_data_key((input).data_owner),(input).purpose,(input).mime,(input).size,
  (input).sha256,(input).version,(input).storage_target,(input).storage_key)
$function$;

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
  OR (job.legacy_receipt_owner IS NOT NULL AND source.data_owner IS DISTINCT FROM proof.legacy_recording_data_owner)
  OR (CASE WHEN job.legacy_receipt_owner IS NULL THEN lumen_audio_recording(source)
   ELSE jsonb_set(lumen_audio_recording(source),'{1}',proof.recording->1) END)
   IS DISTINCT FROM proof.recording THEN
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
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_bind_audio_task(identity uuid, device_value uuid, revision_value integer)
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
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
  IF NOT FOUND OR lumen_data_role(source.data_owner) IS NULL THEN
   RAISE EXCEPTION 'audio recording unavailable' USING ERRCODE='42501';
  END IF;
 END IF;
 INSERT INTO audio_desktop_tasks(task_id,user_id,device_id,permissions_revision,contract_hash,recording)
 VALUES(identity,lumen_uid(),device_value,revision_value,lumen_audio_contract(job),
  CASE WHEN job.media_file IS NOT NULL THEN lumen_audio_recording(source) END);
 PERFORM lumen_audio_task(identity);
END $function$;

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
 AND (job).context_ids='[]'::jsonb AND (job).attachments='[]'::jsonb
 AND (job).service_refs='[]'::jsonb AND (job).history_snapshot='[]'::jsonb
 AND (job).routine_id IS NULL AND (job).media_file IS NULL
 AND (job).photo_import_id IS NULL AND (job).photo_recipe IS NULL
 AND (job).model IS NULL AND (job).persona_choice=''
 AND (job).idempotency_key='coding:'||(run).id::text
 THEN sha256(convert_to(jsonb_build_array((run).id,(run).entry_id,(run).owner_id,
  (run).task_id,(run).generation,(run).entry_revision,(run).repo_revision,
  (run).idempotency_key,(run).request_hash,(run).base_snapshot,(entry).project_id,
  COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),(job).prompt,(job).request_hash,(job).tool_device_id,(job).tools_enabled)::text || CASE WHEN (run).manual_snapshot IS NULL THEN '' ELSE (run).manual_snapshot::text END,'UTF8')) END
$function$;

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
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,
  (job).context_ids,(job).attachments,(job).speech_language)::text,'UTF8')) END
$function$;

-- Recover the exact old file JSON without rewriting its signed snapshot.
CREATE FUNCTION public.lumen_receipt_file(job tasks, input files) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN (job).legacy_receipt_owner IS NULL THEN to_jsonb(input)
 WHEN (input).data_owner=(job).data_owner
  AND ((job).data_owner).user_id=(job).actor_id AND ((job).data_owner).project_id IS NULL
 THEN (to_jsonb(input)-ARRAY['data_owner','owner_user_id','owner_project_id'])
  ||jsonb_build_object('workspace_id',(job).legacy_receipt_owner) END
$$;
REVOKE ALL ON FUNCTION public.lumen_receipt_file(tasks,files) FROM PUBLIC;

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
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),(job).tool_device_id,
 (job).prompt,(job).request_hash,(job).idempotency_key,lumen_receipt_file(job,input_file),options_value)::text,'UTF8')) END
$function$;

CREATE OR REPLACE FUNCTION public.lumen_context_revision()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
 IF ROW(NEW.prompt,NEW.result,NEW.state,NEW.kind,NEW.title,NEW.data_owner,NEW.conversation_id)
 IS DISTINCT FROM ROW(OLD.prompt,OLD.result,OLD.state,OLD.kind,OLD.title,OLD.data_owner,OLD.conversation_id) THEN
  NEW.context_revision := OLD.context_revision+1;
 ELSE
  NEW.context_revision := OLD.context_revision;
 END IF;
 RETURN NEW;
END $function$;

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
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),
  (job).tool_device_id,(job).prompt,(job).request_hash,(job).idempotency_key,(job).speech_language)::text,'UTF8')) END
$function$;

CREATE OR REPLACE FUNCTION public.lumen_drive_can_share(kind text, resource uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT CASE WHEN kind='file' THEN EXISTS(
  SELECT 1 FROM files f
  WHERE f.family=resource AND f.current AND f.purpose='user' AND NOT f.trashed AND (f.data_owner).user_id=lumen_uid())
 ELSE kind='folder' AND EXISTS(
  SELECT 1 FROM file_folders f
  WHERE f.id=resource AND NOT f.trashed AND (f.data_owner).user_id=lumen_uid()) END
$function$;

CREATE OR REPLACE FUNCTION public.lumen_drive_file_write(owner_value lumen_data_owner, resource uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT coalesce(lumen_data_role(owner_value) IN ('manager','editor'),false) OR EXISTS(
 SELECT 1 FROM files f WHERE f.data_owner=owner_value AND f.family=resource AND f.purpose='user'
 AND f.family IN(SELECT s.family FROM lumen_drive_shared_families(true) s))
$function$;
REVOKE ALL ON FUNCTION lumen_drive_file_write(lumen_data_owner,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_file_write(lumen_data_owner,uuid) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_drive_folder_write(owner_value lumen_data_owner, resource uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT coalesce(lumen_data_role(owner_value) IN ('manager','editor'),false) OR EXISTS(
 SELECT 1 FROM lumen_drive_shared_folders(true) f WHERE f.data_owner=owner_value AND f.id=resource)
$function$;
REVOKE ALL ON FUNCTION lumen_drive_folder_write(lumen_data_owner,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_folder_write(lumen_data_owner,uuid) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_drive_migration_busy(target lumen_data_owner, known uuid[])
 RETURNS boolean
 LANGUAGE sql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
 SELECT EXISTS(SELECT 1 FROM public.drive_uploads t
 WHERE t.data_owner=target AND NOT t.completed AND t.id<>ALL(known)
 AND (t.metadata->>'folder') IS NULL)
 AND public.lumen_data_role(target) IN ('manager','editor')
$function$;
REVOKE ALL ON FUNCTION lumen_drive_migration_busy(lumen_data_owner,uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_busy(lumen_data_owner,uuid[]) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_drive_migration_moved(target lumen_data_owner)
 RETURNS boolean
 LANGUAGE sql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
 SELECT public.lumen_data_role(target) IN ('manager','editor') AND EXISTS(
 SELECT 1 FROM public.drive_binding_receipts r
 WHERE r.request->>'legacy_target'=lumen_data_key(target) AND r.result->>'applied'='true')
$function$;
REVOKE ALL ON FUNCTION lumen_drive_migration_moved(lumen_data_owner) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_moved(lumen_data_owner) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_drive_migration_upload(key uuid, device uuid)
 RETURNS TABLE(data_owner lumen_data_owner, metadata jsonb, received bigint)
 LANGUAGE sql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
 SELECT t.data_owner,t.metadata,t.received FROM public.drive_uploads t
 JOIN public.devices d ON d.id=t.device_id
 WHERE t.id=key AND t.user_id=public.lumen_uid() AND t.device_id=device
 AND d.user_id=public.lumen_uid() AND NOT d.revoked AND 'drive'=ANY(d.capabilities)
$function$;
REVOKE ALL ON FUNCTION lumen_drive_migration_upload(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_upload(uuid,uuid) TO lumen_app;

CREATE OR REPLACE FUNCTION public.lumen_finish_compose_pdf_task(identity uuid, expected_origin text, generation_value integer, output_value uuid, report_value jsonb)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE job tasks; result_file files;
BEGIN
 PERFORM lumen_lock_compose_pdf_task(identity,expected_origin);
 SELECT * INTO job FROM tasks WHERE id=identity FOR UPDATE;
 SELECT * INTO result_file FROM files WHERE id=output_value FOR SHARE;
 IF job.state<>'running' OR job.generation<>generation_value OR job.lease_until<=clock_timestamp()
 OR result_file.id IS NULL OR result_file.purpose<>'task_result' OR result_file.mime<>'application/pdf'
 OR result_file.author_id<>job.actor_id OR result_file.data_owner<>job.data_owner
 OR result_file.size NOT BETWEEN 1 AND 67108864 OR result_file.sha256 !~ '^[a-f0-9]{64}$'
 OR result_file.version<>1 OR NOT result_file.current OR result_file.trashed
 OR jsonb_typeof(report_value)<>'object' OR octet_length(report_value::text)>1048576 THEN
  RAISE EXCEPTION 'PDF result not current' USING ERRCODE='42501';
 END IF;
 UPDATE compose_pdf_jobs SET output_id=output_value,output=lumen_receipt_file(job,result_file),report=report_value
 WHERE task_id=identity AND output_id IS NULL;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF result already published' USING ERRCODE='42501'; END IF;
 UPDATE tasks SET state='completed',result='PDF fertig.',revision=revision+1,updated=now(),lease_until=NULL
 WHERE id=identity;
 PERFORM lumen_lock_compose_pdf_task(identity,expected_origin);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_code_plan_task(identity uuid)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE proof code_plan_tasks; job tasks;
BEGIN
 SELECT * INTO proof FROM code_plan_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code plan not owned' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash
 OR (job.idempotency_key NOT LIKE 'code-plan:%' AND job.idempotency_key NOT LIKE 'block-proposal:%' AND job.idempotency_key NOT LIKE 'tool-test:%' AND job.idempotency_key NOT LIKE 'app-change:%') THEN
  RAISE EXCEPTION 'code plan contract changed' USING ERRCODE='42501';
 END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_code_project_origin(identity uuid)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE proof code_project_origins; run code_project_runs; job tasks; entry code_library;
BEGIN
 SELECT * INTO proof FROM code_project_origins WHERE run_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.owner_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code project not owned' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM users WHERE id=proof.owner_id AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code account unavailable' USING ERRCODE='42501'; END IF;
 IF proof.device_id IS NOT NULL THEN
  PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
  PERFORM lumen_lock_code_area(proof.device_id,'tasks');
  PERFORM lumen_lock_code_area(proof.device_id,'artifacts');
 END IF;
 SELECT * INTO run FROM code_project_runs WHERE id=identity;
 SELECT * INTO entry FROM code_library WHERE id=run.entry_id AND NOT archived FOR UPDATE;
 SELECT * INTO job FROM tasks WHERE id=run.task_id FOR SHARE;
 -- The task/file readers can already be waiting behind a run deletion. Do not
 -- invert that order by pinning the run; re-read its immutable contract last.
 SELECT * INTO run FROM code_project_runs WHERE id=identity;
 IF entry.id IS NULL OR job.id IS NULL OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_project_contract(run,job,entry) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'code project origin changed' USING ERRCODE='42501';
 END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_code_tool_task(identity uuid, hold_task boolean DEFAULT true)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE proof code_tool_tasks; job tasks;
BEGIN
 SELECT * INTO proof FROM code_tool_tasks WHERE task_id=identity FOR SHARE;
 IF NOT FOUND THEN RETURN false; END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() THEN
  RAISE EXCEPTION 'code tool not owned' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_code_workflow_device(proof.device_id,proof.permissions_revision);
 PERFORM 1 FROM code_library WHERE id=proof.entry_id AND owner_id=lumen_uid()
 AND kind='tool' AND NOT archived AND revision=proof.entry_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'code tool changed' USING ERRCODE='42501'; END IF;
 IF hold_task THEN
  SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 ELSE
  -- A normal target tool can update its own task on another actor connection.
  -- Device and entry rows stay locked throughout that actual invocation.
  SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid();
 END IF;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_code_tool_contract(job) IS DISTINCT FROM proof.contract_hash
 OR job.idempotency_key NOT LIKE 'code:'||proof.entry_id::text||':%' THEN
  RAISE EXCEPTION 'code tool contract changed' USING ERRCODE='42501';
 END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_compose_pdf_task(identity uuid, expected_origin text, request_access boolean DEFAULT false, request_csrf text DEFAULT NULL::text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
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
 OR lumen_receipt_file(job,input_file) IS DISTINCT FROM proof.source
 OR lumen_compose_pdf_contract(job,input_file,proof.options) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'PDF source or contract changed' USING ERRCODE='42501';
 END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 PERFORM 1 FROM compose_pdf_jobs WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF binding changed' USING ERRCODE='42501'; END IF;
 -- A source/destination lock wait must not retain an expired cookie.
 PERFORM 1 FROM sessions WHERE token_hash=proof.session_hash AND expires>clock_timestamp();
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF session expired' USING ERRCODE='42501'; END IF;
 RETURN jsonb_build_object('input_id',proof.input_id,'source',proof.source,'options',proof.options,
                          'output_id',proof.output_id,'report',proof.report);
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_desktop_task(identity uuid, expected_origin text, request_access boolean, request_device uuid, request_csrf text)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
 proof desktop_app_tasks;
 job tasks;
 live_csrf text;
BEGIN
 SELECT * INTO proof FROM desktop_app_tasks WHERE task_id=identity;
 IF NOT FOUND THEN
  IF request_access AND (request_device IS NOT NULL OR request_csrf IS NOT NULL) THEN
   RAISE EXCEPTION 'app task not bound' USING ERRCODE='42501';
  END IF;
  RETURN false;
 END IF;
 IF proof.user_id IS DISTINCT FROM lumen_uid() OR proof.origin IS DISTINCT FROM expected_origin
 OR (request_access AND (request_device IS DISTINCT FROM proof.device_id OR request_csrf IS NULL)) THEN
  RAISE EXCEPTION 'app task permission revoked' USING ERRCODE='42501';
 END IF;
 SELECT csrf INTO live_csrf FROM sessions WHERE token_hash=proof.session_hash
 AND user_id=proof.user_id AND device_id=proof.device_id;
 IF NOT FOUND OR (request_access AND request_csrf IS DISTINCT FROM live_csrf) THEN
  RAISE EXCEPTION 'app task session revoked' USING ERRCODE='42501';
 END IF;
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,'translate');
 SELECT * INTO job FROM tasks WHERE id=identity AND actor_id=lumen_uid() FOR SHARE;
 IF NOT FOUND OR job.tool_device_id IS DISTINCT FROM proof.device_id
 OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'app task contract changed' USING ERRCODE='42501';
 END IF;
 PERFORM 1 FROM desktop_app_tasks WHERE task_id=identity AND session_hash=proof.session_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task binding revoked' USING ERRCODE='42501'; END IF;
 PERFORM 1 FROM desktop_app_logins WHERE session_hash=proof.session_hash
 AND user_id=proof.user_id AND device_id=proof.device_id AND app=proof.app AND consumed
 AND origin=proof.origin AND permissions_revision=proof.permissions_revision FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'app task origin revoked' USING ERRCODE='42501'; END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 -- Waiting for the task or destination row must not retain an expired cookie.
 PERFORM lumen_lock_desktop_session(proof.device_id,live_csrf,expected_origin,'translate');
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_desktop_task_result(identity uuid, expected_origin text, reader_kind text, reader_device uuid, reader_csrf text, reader_area text)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
 proof desktop_app_tasks;
 current_proof desktop_app_tasks;
 known_bound boolean;
 job tasks;
BEGIN
 SELECT * INTO proof FROM desktop_app_tasks WHERE task_id=identity;
 known_bound := FOUND;
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 IF known_bound AND (reader_kind='legacy' OR proof.user_id IS DISTINCT FROM lumen_uid()
 OR proof.app IS DISTINCT FROM 'compose' OR proof.origin IS DISTINCT FROM expected_origin) THEN
  RAISE EXCEPTION 'result provenance unavailable' USING ERRCODE='42501';
 END IF;
 SELECT * INTO job FROM tasks WHERE id=identity AND lumen_data_role(data_owner) IS NOT NULL FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'result unavailable' USING ERRCODE='42501'; END IF;
 SELECT * INTO current_proof FROM desktop_app_tasks WHERE task_id=identity FOR SHARE;
 IF FOUND IS DISTINCT FROM known_bound OR current_proof IS DISTINCT FROM proof THEN
  -- Never acquire a new reader/session authority after taking the task lock.
  RAISE EXCEPTION 'result classification changed; retry' USING ERRCODE='42501';
 END IF;
 IF reader_kind='compose' AND (job.actor_id IS DISTINCT FROM lumen_uid()
 OR job.kind<>'text_transform' OR job.target<>'server' OR job.tools_enabled
 OR job.parent_id IS NOT NULL OR job.conversation_id IS DISTINCT FROM job.id
 OR job.context_ids IS DISTINCT FROM '[]'::jsonb OR job.attachments IS DISTINCT FROM '[]'::jsonb
 OR job.service_refs IS DISTINCT FROM '[]'::jsonb OR job.history_snapshot IS DISTINCT FROM '[]'::jsonb
 OR job.routine_id IS NOT NULL OR job.media_file IS NOT NULL OR job.photo_import_id IS NOT NULL
 OR job.photo_recipe IS NOT NULL OR job.model IS NOT NULL OR job.persona_choice IS DISTINCT FROM '') THEN
  RAISE EXCEPTION 'result outside Compose scope' USING ERRCODE='42501';
 END IF;
 IF known_bound THEN
  IF job.actor_id IS DISTINCT FROM proof.user_id OR job.tool_device_id IS DISTINCT FROM proof.device_id
  OR lumen_desktop_text_contract(job) IS DISTINCT FROM proof.contract_hash THEN
   RAISE EXCEPTION 'result contract changed' USING ERRCODE='42501';
  END IF;
 END IF;
 IF known_bound OR reader_kind='compose' THEN
  IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,false);
 -- Exact current reader expiry is checked after task/proof/storage waits.
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 RETURN known_bound;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_project_chat_task(identity uuid, expected_origin text)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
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
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 RETURN true;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_lock_project_source(project_id_value uuid, source_kind text, source_id uuid, source_revision integer)
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
 actor uuid := lumen_uid();
 source_record record;
 project_owner uuid;
 storage_id lumen_data_owner;
 source_storage lumen_data_owner;
 source_family uuid;
 anchor_id uuid;
 anchor_created timestamptz;
 link_id uuid := source_id;
 folder_id_value uuid;
 parent_id_value uuid;
 matched boolean := false;
BEGIN
 PERFORM 1 FROM users WHERE id=actor AND active FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 SELECT owner_id INTO project_owner FROM project_collections WHERE id=project_id_value FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 IF project_owner<>actor THEN
  PERFORM 1 FROM project_collection_members WHERE project_id=project_id_value AND user_id=actor FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 END IF;

 IF source_kind='note' THEN
  SELECT data_owner INTO source_record FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision;
  storage_id := source_record.data_owner;

 ELSIF source_kind='file' THEN
  SELECT data_owner INTO source_record FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision;
  storage_id := source_record.data_owner;

 ELSIF source_kind='conversation' THEN
  SELECT data_owner,conversation_id INTO source_record FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision;
  storage_id := source_record.data_owner;
  link_id := source_record.conversation_id;

 ELSE
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF (storage_id).user_id IS NULL THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(storage_id,false);

 IF source_kind='note' THEN
  SELECT data_owner INTO source_record FROM documents
  WHERE id=source_id AND kind='note' AND NOT deleted AND ai_allowed AND revision=source_revision FOR SHARE;
  source_storage := source_record.data_owner;

 ELSIF source_kind='file' THEN
  SELECT data_owner,folder_id,family INTO source_record FROM files
  WHERE id=source_id AND purpose='user' AND current AND NOT trashed AND version=source_revision FOR SHARE;
  source_storage := source_record.data_owner;
  folder_id_value := source_record.folder_id;
  source_family := source_record.family;

 ELSE
  SELECT data_owner,conversation_id INTO source_record FROM tasks
  WHERE id=source_id AND kind='assistant' AND state='completed' AND NOT dismissed AND context_revision=source_revision FOR SHARE;
  source_storage := source_record.data_owner;
  link_id := source_record.conversation_id;

 END IF;
 IF source_storage IS DISTINCT FROM storage_id THEN
  RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501';
 END IF;
 IF source_kind='file' THEN
  -- Match the domain selector, then hold that exact anchor and link instance.
  SELECT a.id,l.created INTO anchor_id,anchor_created
  FROM project_collection_links l JOIN files a ON a.id=l.resource_id
  WHERE l.project_id=project_id_value AND l.kind='file'
  AND a.family=source_family AND a.data_owner=storage_id AND a.purpose='user' AND NOT a.trashed
  ORDER BY l.created,l.resource_id LIMIT 1;
  IF anchor_id IS NOT NULL THEN
   PERFORM 1 FROM files WHERE id=anchor_id AND family=source_family AND data_owner=storage_id
   AND purpose='user' AND NOT trashed FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='file' AND resource_id=anchor_id AND created=anchor_created FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   PERFORM 1 FROM files f JOIN files a ON a.id=anchor_id
   JOIN project_collection_links l ON l.project_id=project_id_value AND l.kind='file' AND l.resource_id=a.id
   WHERE f.id=source_id AND f.version=source_revision AND f.current AND f.purpose='user' AND NOT f.trashed
   AND f.data_owner=storage_id AND f.family=source_family
   AND a.family=f.family AND a.data_owner=f.data_owner AND a.purpose='user' AND NOT a.trashed
   AND l.created=anchor_created;
   IF NOT FOUND THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
   matched := true;
  END IF;
 ELSE
  PERFORM 1 FROM project_collection_links
  WHERE project_id=project_id_value AND kind=source_kind AND resource_id=link_id FOR SHARE;
  matched := FOUND;
 END IF;
 IF NOT matched AND source_kind='file' THEN
  FOR depth IN 1..32 LOOP
   EXIT WHEN folder_id_value IS NULL;
   SELECT parent_id INTO parent_id_value FROM file_folders
   WHERE id=folder_id_value AND data_owner=storage_id AND NOT trashed FOR SHARE;
   EXIT WHEN NOT FOUND;
   PERFORM 1 FROM project_collection_links
   WHERE project_id=project_id_value AND kind='folder' AND resource_id=folder_id_value FOR SHARE;
   IF FOUND THEN matched := true; EXIT; END IF;
   folder_id_value := parent_id_value;
  END LOOP;
 END IF;
 IF NOT matched THEN RAISE EXCEPTION 'project source revoked' USING ERRCODE='42501'; END IF;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_note_permission()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE folder text; inherited boolean;
BEGIN
 IF NEW.kind='note' THEN
  IF TG_OP='UPDATE' AND NEW.ai_allowed IS DISTINCT FROM OLD.ai_allowed
     AND NEW.ai_override IS NOT DISTINCT FROM OLD.ai_override THEN
   NEW.ai_override := NEW.ai_allowed;
  END IF;
  folder := CASE WHEN strpos(NEW.note_path,'/')>0 THEN regexp_replace(NEW.note_path,'/[^/]*$','') ELSE '' END;
  SELECT allowed INTO inherited FROM knowledge_permissions
   WHERE data_owner=NEW.data_owner AND allowed IS NOT NULL
   AND (collection=folder OR starts_with(folder,collection||'/'))
   ORDER BY length(collection) DESC LIMIT 1;
  NEW.ai_allowed := COALESCE(NEW.ai_override,inherited,false);
 END IF;
 RETURN NEW;
END $function$;

CREATE OR REPLACE FUNCTION public.lumen_photo_contains(owner_value lumen_data_owner, folder uuid)
 RETURNS boolean
 LANGUAGE sql
 STABLE
AS $function$
 WITH RECURSIVE ancestors AS (
  SELECT id,parent_id,1 AS depth FROM file_folders
  WHERE id=folder AND data_owner=owner_value AND NOT trashed
  UNION ALL
  SELECT f.id,f.parent_id,a.depth+1 FROM file_folders f JOIN ancestors a ON f.id=a.parent_id
  WHERE f.data_owner=owner_value AND NOT f.trashed AND a.depth<32
 )
 SELECT EXISTS(SELECT 1 FROM ancestors a JOIN photo_libraries p ON p.folder_id=a.id
 WHERE p.data_owner=owner_value AND p.enabled)
$function$;
REVOKE ALL ON FUNCTION lumen_photo_contains(lumen_data_owner,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_photo_contains(lumen_data_owner,uuid) TO lumen_app;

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
 THEN sha256(convert_to(jsonb_build_array((job).actor_id,COALESCE((job).legacy_receipt_owner::text,lumen_data_key((job).data_owner)),(job).tool_device_id,
  (job).prompt,(job).request_hash,(job).idempotency_key,(job).parent_id,(job).conversation_id,
  (job).attachments,(job).speech_language,p.project_id,p.project_revision,p.metadata,p.sources,p.selected)::text,'UTF8')) END
 FROM project_chat_contexts p WHERE p.task_id=(job).id
$function$;

CREATE OR REPLACE FUNCTION public.lumen_read_compose_pdf_task(identity uuid, expected_origin text, reader_kind text, reader_device uuid, reader_csrf text, reader_area text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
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
 OR lumen_receipt_file(job,source_file) IS DISTINCT FROM proof.source
 OR lumen_compose_pdf_contract(job,source_file,proof.options) IS DISTINCT FROM proof.contract_hash THEN
  RAISE EXCEPTION 'PDF source or contract changed' USING ERRCODE='42501';
 END IF;
 IF (job.data_owner).user_id IS DISTINCT FROM lumen_uid() OR (job.data_owner).project_id IS NOT NULL THEN
  RAISE EXCEPTION 'personal data destination unavailable' USING ERRCODE='42501'; END IF;
 PERFORM lumen_lock_data_owner(job.data_owner,true);
 PERFORM 1 FROM compose_pdf_jobs WHERE task_id=identity AND contract_hash=proof.contract_hash FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'PDF binding changed' USING ERRCODE='42501'; END IF;
 IF proof.output_id IS NOT NULL THEN
  SELECT * INTO output_file FROM files WHERE id=proof.output_id FOR SHARE;
  IF output_file.id IS NULL OR lumen_receipt_file(job,output_file) IS DISTINCT FROM proof.output OR job.state<>'completed' THEN
   RAISE EXCEPTION 'PDF output changed' USING ERRCODE='42501';
  END IF;
 END IF;
 PERFORM lumen_lock_task_result_reader(expected_origin,reader_kind,reader_device,reader_csrf,reader_area);
 RETURN jsonb_build_object('input_id',proof.input_id,'source',proof.source,'options',proof.options,
                          'output_id',proof.output_id,'output',proof.output,'report',proof.report);
END $function$;
CREATE POLICY assistant_tool_read ON assistant_tool_calls AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY assistant_tool_write ON assistant_tool_calls AS PERMISSIVE FOR ALL TO public USING(((actor_id = lumen_uid()) AND (lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])))) WITH CHECK(((actor_id = lumen_uid()) AND (lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))));
CREATE POLICY audio_records_owner ON audio_records AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY calendar_owner ON calendar_accounts AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY calendar_proposal_owner ON calendar_proposals AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY code_app_assets_private ON code_app_assets AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM code_library e
  WHERE ((e.id = code_app_assets.entry_id) AND (e.owner_id = lumen_uid()))))));
CREATE POLICY code_app_drafts_private ON code_app_drafts AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM code_library e
  WHERE ((e.id = code_app_drafts.entry_id) AND (e.owner_id = lumen_uid()))))));
CREATE POLICY code_block_runs_private ON code_block_runs AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM code_library e
  WHERE ((e.id = code_block_runs.entry_id) AND (e.owner_id = lumen_uid()))))));
CREATE POLICY code_block_triggers_private ON code_block_triggers AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM code_library e
  WHERE ((e.id = code_block_triggers.entry_id) AND (e.owner_id = lumen_uid()))))));
CREATE POLICY own_receipts ON code_flow_receipts AS PERMISSIVE FOR ALL TO public USING((EXISTS ( SELECT 1
   FROM tasks t
  WHERE ((t.id = code_flow_receipts.task_id) AND (t.actor_id = lumen_uid())))));
CREATE POLICY code_library_private ON code_library AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active()));
CREATE POLICY code_version_owner ON code_library_versions AS PERMISSIVE FOR SELECT TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active()));
CREATE POLICY code_repo_private ON code_project_repos AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM code_library e
  WHERE ((e.id = code_project_repos.entry_id) AND (e.owner_id = lumen_uid()) AND (e.kind = 'code'::text) AND (NOT e.archived))))));
CREATE POLICY code_run_insert ON code_project_runs AS PERMISSIVE FOR INSERT TO public WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM tasks t
  WHERE ((t.id = code_project_runs.task_id) AND (t.actor_id = lumen_uid()) AND (t.generation = code_project_runs.generation))))));
CREATE POLICY code_run_read ON code_project_runs AS PERMISSIVE FOR SELECT TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active()));
CREATE POLICY code_run_update ON code_project_runs AS PERMISSIVE FOR UPDATE TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM tasks t
  WHERE ((t.id = code_project_runs.task_id) AND (t.actor_id = lumen_uid()) AND ((t.generation = code_project_runs.generation) OR (code_project_runs.state = ANY (ARRAY['cancelled'::text, 'failed'::text, 'interrupted'::text]))))))));
CREATE POLICY code_service_events_owner ON code_service_events AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM service_access s
  WHERE ((s.id = code_service_events.service_id) AND (s.user_id = lumen_uid()) AND (NOT s.revoked))))));
CREATE POLICY code_service_inputs_owner ON code_service_inputs AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND lumen_code_account_active())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_code_account_active() AND (EXISTS ( SELECT 1
   FROM service_access s
  WHERE ((s.id = code_service_inputs.service_id) AND (s.user_id = lumen_uid()) AND (NOT s.revoked))))));
CREATE POLICY documents_insert ON documents AS PERMISSIVE FOR INSERT TO public WITH CHECK(((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])) AND (author_id = lumen_uid())));
CREATE POLICY documents_read ON documents AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY documents_update ON documents AS PERMISSIVE FOR UPDATE TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY own_drive_binding_receipts ON drive_binding_receipts AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY share_read ON drive_shares AS PERMISSIVE FOR SELECT TO public USING(((owner_id = lumen_uid()) OR (recipient_id = lumen_uid())));
CREATE POLICY share_write ON drive_shares AS PERMISSIVE FOR ALL TO public USING((owner_id = lumen_uid())) WITH CHECK(((owner_id = lumen_uid()) AND lumen_drive_can_share(resource_kind, resource_id)));
CREATE POLICY drive_edit_events ON events AS PERMISSIVE FOR INSERT TO public WITH CHECK((((kind = ANY (ARRAY['file.created'::text, 'file.updated'::text, 'file.trashed'::text, 'file.restored'::text])) AND (EXISTS ( SELECT 1
   FROM files f
  WHERE ((f.data_owner = events.data_owner) AND (((f.id)::text = (events.payload ->> 'id'::text)) OR ((f.family)::text = (events.payload ->> 'family'::text))) AND (f.purpose = 'user'::text) AND lumen_drive_file_write(f.data_owner, f.family))))) OR ((kind = ANY (ARRAY['folder.created'::text, 'folder.changed'::text])) AND (EXISTS ( SELECT 1
   FROM file_folders f
  WHERE ((f.data_owner = events.data_owner) AND ((f.id)::text = (events.payload ->> 'id'::text)) AND lumen_drive_folder_write(f.data_owner, f.id)))))));
CREATE POLICY drive_shared_events ON events AS PERMISSIVE FOR SELECT TO public USING((((kind ~~ 'file.%'::text) AND (EXISTS ( SELECT 1
   FROM files f
  WHERE ((f.family IN ( SELECT s.family
           FROM lumen_drive_shared_families() s(family))) AND (f.data_owner = events.data_owner) AND (((f.id)::text = (events.payload ->> 'id'::text)) OR ((f.family)::text = (events.payload ->> 'family'::text))))))) OR ((kind ~~ 'folder.%'::text) AND (EXISTS ( SELECT 1
   FROM lumen_drive_shared_folders() f(id, data_owner)
  WHERE ((f.data_owner = events.data_owner) AND ((f.id)::text = (events.payload ->> 'id'::text))))))));
CREATE POLICY events_insert ON events AS PERMISSIVE FOR INSERT TO public WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY events_read ON events AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY project_events_insert ON events AS PERMISSIVE FOR INSERT TO public WITH CHECK((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY project_events_read ON events AS PERMISSIVE FOR SELECT TO public USING((lumen_collection_role(project_id) IS NOT NULL));
CREATE POLICY drive_shared_favorites ON file_favorites AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (EXISTS ( SELECT 1
   FROM files f
  WHERE ((f.family = file_favorites.family) AND (f.data_owner = file_favorites.data_owner) AND (f.purpose = 'user'::text) AND f.current))))) WITH CHECK(((user_id = lumen_uid()) AND (EXISTS ( SELECT 1
   FROM files f
  WHERE ((f.family = file_favorites.family) AND (f.data_owner = file_favorites.data_owner) AND (f.purpose = 'user'::text) AND f.current)))));
CREATE POLICY own_rows ON file_favorites AS PERMISSIVE FOR ALL TO public USING(((user_id = (current_setting('lumen.user_id'::text))::uuid) AND (lumen_data_role(data_owner) IS NOT NULL))) WITH CHECK(((user_id = (current_setting('lumen.user_id'::text))::uuid) AND (lumen_data_role(data_owner) IS NOT NULL)));
CREATE POLICY drive_add_folders ON file_folders AS PERMISSIVE FOR INSERT TO public WITH CHECK(lumen_drive_folder_write(data_owner, parent_id));
CREATE POLICY drive_edit_folders ON file_folders AS PERMISSIVE FOR UPDATE TO public USING(lumen_drive_folder_write(data_owner, id)) WITH CHECK(lumen_drive_folder_write(data_owner, id));
CREATE POLICY drive_shared_folders ON file_folders AS PERMISSIVE FOR SELECT TO public USING((((NOT trashed) AND (id IN ( SELECT s.id
   FROM lumen_drive_shared_folders() s(id, data_owner)))) OR (id IN ( SELECT s.id
   FROM lumen_drive_shared_folders(true) s(id, data_owner))) OR (parent_id IN ( SELECT s.id
   FROM lumen_drive_shared_folders(true) s(id, data_owner)))));
CREATE POLICY read_rows ON file_folders AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON file_folders AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY drive_add_files ON files AS PERMISSIVE FOR INSERT TO public WITH CHECK(((purpose = 'user'::text) AND (author_id = lumen_uid()) AND (lumen_drive_file_write(data_owner, family) OR lumen_drive_folder_write(data_owner, folder_id))));
CREATE POLICY drive_edit_files ON files AS PERMISSIVE FOR UPDATE TO public USING(((purpose = 'user'::text) AND lumen_drive_file_write(data_owner, family))) WITH CHECK(((purpose = 'user'::text) AND (lumen_drive_file_write(data_owner, family) OR lumen_drive_folder_write(data_owner, folder_id))));
CREATE POLICY drive_shared_files ON files AS PERMISSIVE FOR SELECT TO public USING(((purpose = 'user'::text) AND ((family IN ( SELECT s.family
   FROM lumen_drive_shared_families() s(family))) OR (family IN ( SELECT s.family
   FROM lumen_drive_shared_families(true) s(family))) OR (folder_id IN ( SELECT s.id
   FROM lumen_drive_shared_folders(true) s(id, data_owner))))));
CREATE POLICY read_rows ON files AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON files AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY handoff_read ON handoffs AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY handoff_write ON handoffs AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY household_read ON household AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY household_write ON household AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY inbox_task_owner ON inbox_tasks AS PERMISSIVE FOR ALL TO public USING((owner_id = lumen_uid())) WITH CHECK((owner_id = lumen_uid()));
CREATE POLICY own_installation_setup ON installation_setup AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY knowledge_permissions_read ON knowledge_permissions AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY knowledge_permissions_write ON knowledge_permissions AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = 'manager'::text)) WITH CHECK((lumen_data_role(data_owner) = 'manager'::text));
CREATE POLICY mail_owner ON mail_accounts AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY mail_draft_owner ON mail_drafts AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY memory_forgotten_access ON memory_forgotten AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY own_memory_operations ON memory_operations AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY own_memory_preferences ON memory_preferences AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY mobile_push_owner ON mobile_push_tokens AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY collections_delete ON note_collections AS PERMISSIVE FOR DELETE TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY collections_insert ON note_collections AS PERMISSIVE FOR INSERT TO public WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY collections_read ON note_collections AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY own_receipts ON note_receipts AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY note_versions_read ON note_versions AS PERMISSIVE FOR SELECT TO public USING((EXISTS ( SELECT 1
   FROM documents d
  WHERE ((d.id = note_versions.document_id) AND (d.kind = 'note'::text)))));
CREATE POLICY own_notification_preferences ON notification_preferences AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY own_notifications ON notifications AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) IS NOT NULL)));
CREATE POLICY outbox_owner ON outbox AS PERMISSIVE FOR ALL TO public USING((EXISTS ( SELECT 1
   FROM tasks t
  WHERE ((t.id = outbox.task_id) AND (t.actor_id = (current_setting('lumen.user_id'::text, true))::uuid))))) WITH CHECK((EXISTS ( SELECT 1
   FROM tasks t
  WHERE ((t.id = outbox.task_id) AND (t.actor_id = (current_setting('lumen.user_id'::text, true))::uuid)))));
CREATE POLICY own_persona ON persona_preferences AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY delete_rows ON photo_album_items AS PERMISSIVE FOR DELETE TO public USING((EXISTS ( SELECT 1
   FROM photo_albums a
  WHERE ((a.id = photo_album_items.album_id) AND (lumen_data_role(a.data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))))));
CREATE POLICY insert_rows ON photo_album_items AS PERMISSIVE FOR INSERT TO public WITH CHECK(((lumen_data_role(data_owner) IS NOT NULL) AND (EXISTS ( SELECT 1
   FROM photo_albums a
  WHERE ((a.id = photo_album_items.album_id) AND (lumen_data_role(a.data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])))))));
CREATE POLICY read_rows ON photo_album_items AS PERMISSIVE FOR SELECT TO public USING(((lumen_data_role(data_owner) IS NOT NULL) AND (EXISTS ( SELECT 1
   FROM photo_albums a
  WHERE (a.id = photo_album_items.album_id)))));
CREATE POLICY read_rows ON photo_albums AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_albums AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_analysis AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_analysis AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_faces AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_faces AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_import_items AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_import_items AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_imports AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_imports AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_labels AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_labels AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_libraries AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_libraries AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = 'manager'::text)) WITH CHECK((lumen_data_role(data_owner) = 'manager'::text));
CREATE POLICY own_rows ON photo_locked_assets AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY own_rows ON photo_locks AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY read_rows ON photo_people AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_people AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photo_variants AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photo_variants AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY read_rows ON photos AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON photos AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY readable ON project_chat_contexts AS PERMISSIVE FOR SELECT TO public USING((EXISTS ( SELECT 1
   FROM tasks
  WHERE (tasks.id = project_chat_contexts.task_id))));
CREATE POLICY writable ON project_chat_contexts AS PERMISSIVE FOR INSERT TO public WITH CHECK(((EXISTS ( SELECT 1
   FROM tasks
  WHERE ((tasks.id = project_chat_contexts.task_id) AND (tasks.actor_id = lumen_uid())))) AND (lumen_collection_role(project_id) IS NOT NULL)));
CREATE POLICY collection_link_read ON project_collection_links AS PERMISSIVE FOR SELECT TO public USING((lumen_collection_role(project_id) IS NOT NULL));
CREATE POLICY collection_link_write ON project_collection_links AS PERMISSIVE FOR ALL TO public USING((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY collection_member_read ON project_collection_members AS PERMISSIVE FOR SELECT TO public USING((lumen_collection_role(project_id) IS NOT NULL));
CREATE POLICY collection_member_write ON project_collection_members AS PERMISSIVE FOR ALL TO public USING((lumen_collection_role(project_id) = 'manager'::text)) WITH CHECK((lumen_collection_role(project_id) = 'manager'::text));
CREATE POLICY collection_insert ON project_collections AS PERMISSIVE FOR INSERT TO public WITH CHECK((owner_id = lumen_uid()));
CREATE POLICY collection_read ON project_collections AS PERMISSIVE FOR SELECT TO public USING(((owner_id = lumen_uid()) OR (lumen_collection_role(id) IS NOT NULL)));
CREATE POLICY collection_update ON project_collections AS PERMISSIVE FOR UPDATE TO public USING((lumen_collection_role(id) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_collection_role(id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY project_items_insert ON project_items AS PERMISSIVE FOR INSERT TO public WITH CHECK((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY project_items_read ON project_items AS PERMISSIVE FOR SELECT TO public USING((lumen_collection_role(project_id) IS NOT NULL));
CREATE POLICY project_items_update ON project_items AS PERMISSIVE FOR UPDATE TO public USING((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY project_runs_insert ON project_runs AS PERMISSIVE FOR INSERT TO public WITH CHECK((lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY project_runs_read ON project_runs AS PERMISSIVE FOR SELECT TO public USING((lumen_collection_role(project_id) IS NOT NULL));
CREATE POLICY project_task_actions_own ON project_task_actions AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_collection_role(project_id) IS NOT NULL))) WITH CHECK(((user_id = lumen_uid()) AND (lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text]))));
CREATE POLICY project_task_reminders_own ON project_task_reminders AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_collection_role(project_id) IS NOT NULL))) WITH CHECK(((user_id = lumen_uid()) AND (lumen_collection_role(project_id) IS NOT NULL)));
CREATE POLICY source_read ON project_web_links AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY source_write ON project_web_links AS PERMISSIVE FOR ALL TO public USING(((owner_id = lumen_uid()) AND (lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])))) WITH CHECK(((owner_id = lumen_uid()) AND (lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))));
CREATE POLICY proposals_read ON proposals AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY proposals_write ON proposals AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY mark_read ON reader_marks AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY mark_write ON reader_marks AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY own_findings ON routine_findings AS PERMISSIVE FOR ALL TO public USING((EXISTS ( SELECT 1
   FROM routines r
  WHERE ((r.id = routine_findings.routine_id) AND (r.user_id = lumen_uid()))))) WITH CHECK((EXISTS ( SELECT 1
   FROM routines r
  WHERE ((r.id = routine_findings.routine_id) AND (r.user_id = lumen_uid())))));
CREATE POLICY own_routines ON routines AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) IS NOT NULL) AND ((project_id IS NULL) OR (lumen_collection_role(project_id) IS NOT NULL)))) WITH CHECK(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])) AND ((project_id IS NULL) OR (lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])))));
CREATE POLICY project_routines_read ON routines AS PERMISSIVE FOR SELECT TO public USING(((project_id IS NOT NULL) AND (lumen_collection_role(project_id) IS NOT NULL)));
CREATE POLICY project_routines_update ON routines AS PERMISSIVE FOR UPDATE TO public USING(((project_id IS NOT NULL) AND (lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text])))) WITH CHECK(((project_id IS NOT NULL) AND (lumen_collection_role(project_id) = ANY (ARRAY['manager'::text, 'editor'::text]))));
CREATE POLICY service_owner ON service_access AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) IS NOT NULL))) WITH CHECK(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY service_call_owner ON service_calls AS PERMISSIVE FOR ALL TO public USING(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) IS NOT NULL))) WITH CHECK(((user_id = lumen_uid()) AND (lumen_data_role(data_owner) = 'manager'::text)));
CREATE POLICY shared_version_delete ON shared_vault_versions AS PERMISSIVE FOR DELETE TO public USING((lumen_vault_role(vault_id) = 'owner'::text));
CREATE POLICY shared_version_insert ON shared_vault_versions AS PERMISSIVE FOR INSERT TO public WITH CHECK(((lumen_vault_role(vault_id) = ANY (ARRAY['owner'::text, 'editor'::text])) AND (epoch = ( SELECT shared_vaults.epoch
   FROM shared_vaults
  WHERE (shared_vaults.id = shared_vault_versions.vault_id)))));
CREATE POLICY shared_version_read ON shared_vault_versions AS PERMISSIVE FOR SELECT TO public USING(((lumen_vault_role(vault_id) = 'owner'::text) OR ((lumen_vault_role(vault_id) IS NOT NULL) AND (epoch = ( SELECT shared_vaults.epoch
   FROM shared_vaults
  WHERE (shared_vaults.id = shared_vault_versions.vault_id))))));
CREATE POLICY shared_version_update ON shared_vault_versions AS PERMISSIVE FOR UPDATE TO public USING((lumen_vault_role(vault_id) = ANY (ARRAY['owner'::text, 'editor'::text])));
CREATE POLICY shared_change ON shared_vaults AS PERMISSIVE FOR UPDATE TO public USING((owner_id = lumen_uid())) WITH CHECK((owner_id = lumen_uid()));
CREATE POLICY shared_create ON shared_vaults AS PERMISSIVE FOR INSERT TO public WITH CHECK((owner_id = lumen_uid()));
CREATE POLICY shared_read ON shared_vaults AS PERMISSIVE FOR SELECT TO public USING(((owner_id = lumen_uid()) OR (lumen_vault_role(id) IS NOT NULL)));
CREATE POLICY source_read ON sources AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY source_write ON sources AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = 'manager'::text)) WITH CHECK((lumen_data_role(data_owner) = 'manager'::text));
CREATE POLICY own_sync_preferences ON sync_preferences AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY read_rows ON tasks AS PERMISSIVE FOR SELECT TO public USING((lumen_data_role(data_owner) IS NOT NULL));
CREATE POLICY write_rows ON tasks AS PERMISSIVE FOR ALL TO public USING((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text]))) WITH CHECK((lumen_data_role(data_owner) = ANY (ARRAY['manager'::text, 'editor'::text])));
CREATE POLICY own_catalogue ON vault_catalogues AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY member_read ON vault_members AS PERMISSIVE FOR SELECT TO public USING((lumen_vault_role(vault_id) IS NOT NULL));
CREATE POLICY member_write ON vault_members AS PERMISSIVE FOR ALL TO public USING((lumen_vault_role(vault_id) = 'owner'::text)) WITH CHECK((lumen_vault_role(vault_id) = 'owner'::text));
CREATE POLICY vault_unlock_owner ON vault_unlock_requests AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY own_vault_use ON vault_use_requests AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
CREATE POLICY vault_owner ON vault_versions AS PERMISSIVE FOR ALL TO public USING((user_id = lumen_uid())) WITH CHECK((user_id = lumen_uid()));
