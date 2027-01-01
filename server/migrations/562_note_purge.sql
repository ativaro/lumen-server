-- Deleting a note for good (`rust/src/purge/notes.rs`) drops its versions: only who manages its owner may.
CREATE POLICY note_versions_purge ON note_versions FOR DELETE USING(
 EXISTS(SELECT 1 FROM documents d WHERE d.id=document_id AND d.kind='note' AND d.deleted
   AND lumen_data_role(d.data_owner)='manager'));
GRANT DELETE ON note_versions TO lumen_app;
