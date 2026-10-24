-- Same drained migration transaction as 158. Never deploy independently.
DO $$ BEGIN
 IF (SELECT count(*) FROM assistant_tool_calls)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='assistant_tool_calls')
 OR EXISTS(SELECT 1 FROM assistant_tool_calls target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: assistant_tool_calls'; END IF;
 IF (SELECT count(*) FROM calendar_accounts)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='calendar_accounts')
 OR EXISTS(SELECT 1 FROM calendar_accounts target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: calendar_accounts'; END IF;
 IF (SELECT count(*) FROM calendar_proposals)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='calendar_proposals')
 OR EXISTS(SELECT 1 FROM calendar_proposals target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: calendar_proposals'; END IF;
 IF (SELECT count(*) FROM documents)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='documents')
 OR EXISTS(SELECT 1 FROM documents target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: documents'; END IF;
 IF (SELECT count(*) FROM drive_uploads)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='drive_uploads')
 OR EXISTS(SELECT 1 FROM drive_uploads target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: drive_uploads'; END IF;
 IF (SELECT count(*) FROM events)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='events')
 OR EXISTS(SELECT 1 FROM events target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: events'; END IF;
 IF (SELECT count(*) FROM file_favorites)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='file_favorites')
 OR EXISTS(SELECT 1 FROM file_favorites target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: file_favorites'; END IF;
 IF (SELECT count(*) FROM file_folders)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='file_folders')
 OR EXISTS(SELECT 1 FROM file_folders target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: file_folders'; END IF;
 IF (SELECT count(*) FROM files)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='files')
 OR EXISTS(SELECT 1 FROM files target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: files'; END IF;
 IF (SELECT count(*) FROM handoffs)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='handoffs')
 OR EXISTS(SELECT 1 FROM handoffs target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: handoffs'; END IF;
 IF (SELECT count(*) FROM household)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='household')
 OR EXISTS(SELECT 1 FROM household target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: household'; END IF;
 IF (SELECT count(*) FROM knowledge_permissions)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='knowledge_permissions')
 OR EXISTS(SELECT 1 FROM knowledge_permissions target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: knowledge_permissions'; END IF;
 IF (SELECT count(*) FROM mail_accounts)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='mail_accounts')
 OR EXISTS(SELECT 1 FROM mail_accounts target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: mail_accounts'; END IF;
 IF (SELECT count(*) FROM mail_drafts)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='mail_drafts')
 OR EXISTS(SELECT 1 FROM mail_drafts target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: mail_drafts'; END IF;
 IF (SELECT count(*) FROM memory_forgotten)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='memory_forgotten')
 OR EXISTS(SELECT 1 FROM memory_forgotten target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: memory_forgotten'; END IF;
 IF (SELECT count(*) FROM note_collections)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='note_collections')
 OR EXISTS(SELECT 1 FROM note_collections target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: note_collections'; END IF;
 IF (SELECT count(*) FROM notifications)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='notifications')
 OR EXISTS(SELECT 1 FROM notifications target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: notifications'; END IF;
 IF (SELECT count(*) FROM photo_album_items)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_album_items')
 OR EXISTS(SELECT 1 FROM photo_album_items target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_album_items'; END IF;
 IF (SELECT count(*) FROM photo_albums)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_albums')
 OR EXISTS(SELECT 1 FROM photo_albums target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_albums'; END IF;
 IF (SELECT count(*) FROM photo_analysis)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_analysis')
 OR EXISTS(SELECT 1 FROM photo_analysis target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_analysis'; END IF;
 IF (SELECT count(*) FROM photo_faces)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_faces')
 OR EXISTS(SELECT 1 FROM photo_faces target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_faces'; END IF;
 IF (SELECT count(*) FROM photo_import_items)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_import_items')
 OR EXISTS(SELECT 1 FROM photo_import_items target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_import_items'; END IF;
 IF (SELECT count(*) FROM photo_imports)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_imports')
 OR EXISTS(SELECT 1 FROM photo_imports target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_imports'; END IF;
 IF (SELECT count(*) FROM photo_labels)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_labels')
 OR EXISTS(SELECT 1 FROM photo_labels target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_labels'; END IF;
 IF (SELECT count(*) FROM photo_libraries)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_libraries')
 OR EXISTS(SELECT 1 FROM photo_libraries target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_libraries'; END IF;
 IF (SELECT count(*) FROM photo_locks)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_locks')
 OR EXISTS(SELECT 1 FROM photo_locks target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_locks'; END IF;
 IF (SELECT count(*) FROM photo_people)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_people')
 OR EXISTS(SELECT 1 FROM photo_people target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_people'; END IF;
 IF (SELECT count(*) FROM photo_variants)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photo_variants')
 OR EXISTS(SELECT 1 FROM photo_variants target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photo_variants'; END IF;
 IF (SELECT count(*) FROM photos)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='photos')
 OR EXISTS(SELECT 1 FROM photos target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: photos'; END IF;
 IF (SELECT count(*) FROM project_web_links)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='project_web_links')
 OR EXISTS(SELECT 1 FROM project_web_links target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: project_web_links'; END IF;
 IF (SELECT count(*) FROM proposals)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='proposals')
 OR EXISTS(SELECT 1 FROM proposals target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: proposals'; END IF;
 IF (SELECT count(*) FROM reader_marks)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='reader_marks')
 OR EXISTS(SELECT 1 FROM reader_marks target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: reader_marks'; END IF;
 IF (SELECT count(*) FROM routine_findings)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='routine_findings')
 OR EXISTS(SELECT 1 FROM routine_findings target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: routine_findings'; END IF;
 IF (SELECT count(*) FROM routines)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='routines')
 OR EXISTS(SELECT 1 FROM routines target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: routines'; END IF;
 IF (SELECT count(*) FROM service_access)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='service_access')
 OR EXISTS(SELECT 1 FROM service_access target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: service_access'; END IF;
 IF (SELECT count(*) FROM service_calls)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='service_calls')
 OR EXISTS(SELECT 1 FROM service_calls target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: service_calls'; END IF;
 IF (SELECT count(*) FROM sources)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='sources')
 OR EXISTS(SELECT 1 FROM sources target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: sources'; END IF;
 IF (SELECT count(*) FROM tasks)<>(SELECT row_count FROM pg_temp.lumen_owner_cut_counts WHERE table_name='tasks')
 OR EXISTS(SELECT 1 FROM tasks target LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
  WHERE target.data_owner IS DISTINCT FROM source.data_owner) THEN
  RAISE EXCEPTION 'ownership row parity failed: tasks'; END IF;
END $$;
ALTER TABLE assistant_tool_calls DROP CONSTRAINT assistant_tool_calls_workspace_id_fkey;
ALTER TABLE calendar_accounts DROP CONSTRAINT calendar_accounts_workspace_id_fkey;
ALTER TABLE calendar_proposals DROP CONSTRAINT calendar_proposals_workspace_id_fkey;
ALTER TABLE documents DROP CONSTRAINT documents_workspace_id_fkey;
ALTER TABLE drive_uploads DROP CONSTRAINT drive_uploads_workspace_id_fkey;
ALTER TABLE events DROP CONSTRAINT events_workspace_id_fkey;
ALTER TABLE file_favorites DROP CONSTRAINT file_favorites_workspace_id_fkey;
ALTER TABLE file_folders DROP CONSTRAINT file_folders_workspace_id_fkey;
ALTER TABLE file_folders DROP CONSTRAINT folder_parent_workspace;
ALTER TABLE files DROP CONSTRAINT files_workspace_id_fkey;
ALTER TABLE handoffs DROP CONSTRAINT handoffs_workspace_id_fkey;
ALTER TABLE household DROP CONSTRAINT household_workspace_id_fkey;
ALTER TABLE knowledge_permissions DROP CONSTRAINT knowledge_permissions_workspace_id_fkey;
ALTER TABLE mail_accounts DROP CONSTRAINT mail_accounts_workspace_id_fkey;
ALTER TABLE mail_drafts DROP CONSTRAINT mail_drafts_workspace_id_fkey;
ALTER TABLE memory_forgotten DROP CONSTRAINT memory_forgotten_workspace_id_fkey;
ALTER TABLE note_collections DROP CONSTRAINT note_collections_workspace_id_fkey;
ALTER TABLE notifications DROP CONSTRAINT notifications_workspace_id_fkey;
ALTER TABLE photo_album_items DROP CONSTRAINT photo_album_items_source_id_workspace_id_fkey;
ALTER TABLE photo_albums DROP CONSTRAINT photo_albums_workspace_id_fkey;
ALTER TABLE photo_analysis DROP CONSTRAINT photo_analysis_file_id_workspace_id_fkey;
ALTER TABLE photo_faces DROP CONSTRAINT photo_faces_file_id_workspace_id_fkey;
ALTER TABLE photo_faces DROP CONSTRAINT photo_faces_person_id_workspace_id_fkey;
ALTER TABLE photo_import_items DROP CONSTRAINT photo_import_items_file_id_workspace_id_fkey;
ALTER TABLE photo_import_items DROP CONSTRAINT photo_import_items_import_id_workspace_id_fkey;
ALTER TABLE photo_imports DROP CONSTRAINT photo_imports_workspace_id_fkey;
ALTER TABLE photo_labels DROP CONSTRAINT photo_labels_family_workspace_id_fkey;
ALTER TABLE photo_libraries DROP CONSTRAINT photo_libraries_folder_id_workspace_id_fkey;
ALTER TABLE photo_libraries DROP CONSTRAINT photo_libraries_workspace_id_fkey;
ALTER TABLE photo_locks DROP CONSTRAINT photo_locks_workspace_id_fkey;
ALTER TABLE photo_people DROP CONSTRAINT photo_people_workspace_id_fkey;
ALTER TABLE photo_variants DROP CONSTRAINT photo_variants_file_id_workspace_id_fkey;
ALTER TABLE photo_variants DROP CONSTRAINT photo_variants_workspace_id_fkey;
ALTER TABLE photos DROP CONSTRAINT photos_file_id_workspace_id_fkey;
ALTER TABLE photos DROP CONSTRAINT photos_preview_id_workspace_id_fkey;
ALTER TABLE photos DROP CONSTRAINT photos_thumbnail_id_workspace_id_fkey;
ALTER TABLE photos DROP CONSTRAINT photos_workspace_id_fkey;
ALTER TABLE project_web_links DROP CONSTRAINT project_web_links_workspace_id_fkey;
ALTER TABLE proposals DROP CONSTRAINT proposals_workspace_id_fkey;
ALTER TABLE reader_marks DROP CONSTRAINT reader_marks_workspace_id_fkey;
ALTER TABLE routine_findings DROP CONSTRAINT routine_findings_workspace_id_fkey;
ALTER TABLE routines DROP CONSTRAINT routines_workspace_id_fkey;
ALTER TABLE service_access DROP CONSTRAINT service_access_workspace_id_fkey;
ALTER TABLE service_calls DROP CONSTRAINT service_calls_workspace_id_fkey;
ALTER TABLE sources DROP CONSTRAINT sources_workspace_id_fkey;
ALTER TABLE tasks DROP CONSTRAINT tasks_workspace_id_fkey;
ALTER TABLE assistant_tool_calls DROP COLUMN workspace_id;
ALTER TABLE calendar_accounts DROP COLUMN workspace_id;
ALTER TABLE calendar_proposals DROP COLUMN workspace_id;
ALTER TABLE documents DROP COLUMN workspace_id;
ALTER TABLE drive_uploads DROP COLUMN workspace_id;
ALTER TABLE events DROP COLUMN workspace_id;
ALTER TABLE file_favorites DROP COLUMN workspace_id;
ALTER TABLE file_folders DROP COLUMN workspace_id;
ALTER TABLE files DROP COLUMN workspace_id;
ALTER TABLE handoffs DROP COLUMN workspace_id;
ALTER TABLE household DROP COLUMN workspace_id;
ALTER TABLE knowledge_permissions DROP COLUMN workspace_id;
ALTER TABLE mail_accounts DROP COLUMN workspace_id;
ALTER TABLE mail_drafts DROP COLUMN workspace_id;
ALTER TABLE memory_forgotten DROP COLUMN workspace_id;
ALTER TABLE note_collections DROP COLUMN workspace_id;
ALTER TABLE notifications DROP COLUMN workspace_id;
ALTER TABLE photo_album_items DROP COLUMN workspace_id;
ALTER TABLE photo_albums DROP COLUMN workspace_id;
ALTER TABLE photo_analysis DROP COLUMN workspace_id;
ALTER TABLE photo_faces DROP COLUMN workspace_id;
ALTER TABLE photo_import_items DROP COLUMN workspace_id;
ALTER TABLE photo_imports DROP COLUMN workspace_id;
ALTER TABLE photo_labels DROP COLUMN workspace_id;
ALTER TABLE photo_libraries DROP COLUMN workspace_id;
ALTER TABLE photo_locks DROP COLUMN workspace_id;
ALTER TABLE photo_people DROP COLUMN workspace_id;
ALTER TABLE photo_variants DROP COLUMN workspace_id;
ALTER TABLE photos DROP COLUMN workspace_id;
ALTER TABLE project_web_links DROP COLUMN workspace_id;
ALTER TABLE proposals DROP COLUMN workspace_id;
ALTER TABLE reader_marks DROP COLUMN workspace_id;
ALTER TABLE routine_findings DROP COLUMN workspace_id;
ALTER TABLE routines DROP COLUMN workspace_id;
ALTER TABLE service_access DROP COLUMN workspace_id;
ALTER TABLE service_calls DROP COLUMN workspace_id;
ALTER TABLE sources DROP COLUMN workspace_id;
ALTER TABLE tasks DROP COLUMN workspace_id;
ALTER INDEX documents_collection_owner_cut RENAME TO documents_collection;
ALTER INDEX documents_workspace_owner_cut RENAME TO documents_owner;
ALTER INDEX drive_uploads_workspace_owner_cut RENAME TO drive_uploads_owner;
ALTER INDEX events_workspace_owner_cut RENAME TO events_owner;
ALTER INDEX folder_sibling_name_owner_cut RENAME TO folder_sibling_name;
ALTER INDEX drive_shared_folder_files_owner_cut RENAME TO drive_shared_folder_files;
ALTER INDEX files_current_name_owner_cut RENAME TO files_current_name;
ALTER INDEX files_photo_feed_owner_cut RENAME TO files_photo_feed;
ALTER INDEX files_photo_workspace_owner_cut RENAME TO files_photo_owner;
ALTER INDEX files_workspace_purpose_owner_cut RENAME TO files_owner_purpose;
ALTER INDEX household_due_owner_cut RENAME TO household_due;
ALTER INDEX photo_albums_feed_owner_cut RENAME TO photo_albums_feed;
ALTER INDEX photo_faces_people_owner_cut RENAME TO photo_faces_people;
ALTER INDEX tasks_workspace_owner_cut RENAME TO tasks_owner;
ALTER INDEX photo_libraries_owner_cut RENAME TO photo_libraries_owner_key;
ALTER TABLE knowledge_permissions ADD CONSTRAINT knowledge_permissions_pkey PRIMARY KEY USING INDEX knowledge_permissions_owner_cut;
ALTER TABLE memory_forgotten ADD CONSTRAINT memory_forgotten_pkey PRIMARY KEY USING INDEX memory_forgotten_owner_cut;
ALTER TABLE note_collections ADD CONSTRAINT note_collections_pkey PRIMARY KEY USING INDEX note_collections_owner_cut;
ALTER TABLE photo_libraries DROP CONSTRAINT photo_libraries_id_key;
ALTER TABLE photo_libraries ADD CONSTRAINT photo_libraries_pkey PRIMARY KEY(id);
ALTER TABLE project_collections DROP COLUMN legacy_scope;
DROP TABLE memberships;
DROP TABLE workspaces;
DROP FUNCTION lumen_role(uuid);
