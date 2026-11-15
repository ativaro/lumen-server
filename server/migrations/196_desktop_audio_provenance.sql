-- 195 recreated the desktop task provenance trigger for Photos and left out the Audio Studio kinds
-- that 136 had added, so Audio Studio desktop tasks lost their insert provenance and could no longer
-- bind to their device grant. One trigger again covers Compose, Audio Studio and Photos.
DROP TRIGGER desktop_app_task_insert_provenance ON tasks;
CREATE TRIGGER desktop_app_task_insert_provenance AFTER INSERT ON tasks
FOR EACH ROW WHEN(NEW.kind IN ('text_transform','transcription','speech','radio_script','meeting_summary',
 'photo_process','photo_ocr','photo_analyze','photo_edit','photo_import')
 AND NEW.target='server' AND NOT NEW.tools_enabled AND NEW.tool_device_id IS NOT NULL)
EXECUTE FUNCTION lumen_record_desktop_task_insert();
