-- Local wall time, without rewriting Drive versions or notifying sync clients.
ALTER TABLE files ADD COLUMN taken timestamp;
-- What the reader before this one stored stays visible from the first minute: the day as it was shown, with the
-- time where it is one. The pass in the background reads the files again, which takes hours in a large library.
UPDATE files f SET taken=(p.day || coalesce(' ' || substring(p.rest FROM '^[ T](([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?)'),''))::timestamp
 FROM (SELECT file_id,replace(left(metadata->>'captured_local',10),':','-') AS day,
   substr(metadata->>'captured_local',11) AS rest FROM photos) p
 WHERE f.id=p.file_id AND p.day ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid(p.day,'date');
CREATE INDEX files_space_taken ON files(owner_user_id,owner_project_id,
 (coalesce(taken, created AT TIME ZONE 'UTC')) DESC,id DESC)
 WHERE current AND purpose='user';
CREATE INDEX files_live_still ON files(folder_id, lower(regexp_replace(name,'[.][^.]+$','')))
 WHERE current AND NOT trashed AND purpose='user' AND mime IN ('image/jpeg','image/heic','image/heif');
CREATE INDEX files_video_capture ON files(id)
 WHERE current AND purpose='user' AND mime LIKE 'video/%';
CREATE INDEX photos_old_capture ON photos(file_id) WHERE processor_version<2;

-- A video may have metadata before its first playback. Never allow a partial pair of previews.
ALTER TABLE photos
 ALTER COLUMN thumbnail_id DROP NOT NULL, ALTER COLUMN preview_id DROP NOT NULL,
 ALTER COLUMN width DROP NOT NULL, ALTER COLUMN height DROP NOT NULL,
 ADD CONSTRAINT photos_complete_preview CHECK (
   num_nonnulls(thumbnail_id,preview_id,width,height) IN (0,4));

-- Same role sets as 503. Keep every WITH CHECK, the album lookup, and private locks intact.
DO $$
DECLARE rel text;
BEGIN
 FOREACH rel IN ARRAY ARRAY['photos','photo_analysis','photo_faces','photo_people','photo_variants',
    'photo_labels','photo_imports','photo_import_items','photo_albums','photo_libraries']
 LOOP
  EXECUTE format('ALTER POLICY read_rows ON %I USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())))',rel);
  EXECUTE format('ALTER POLICY write_rows ON %I USING (data_owner=ANY(ARRAY(
    SELECT owner FROM (SELECT lumen_data_destinations() AS owner) d
    WHERE lumen_data_role(owner)=ANY(%L::text[]))))', rel,
    CASE WHEN rel='photo_libraries' THEN '{manager}' ELSE '{manager,editor}' END);
 END LOOP;
END $$;
ALTER POLICY read_rows ON photo_album_items USING (
 data_owner=ANY(ARRAY(SELECT lumen_data_destinations())) AND
 EXISTS (SELECT 1 FROM photo_albums a WHERE a.id=photo_album_items.album_id));

-- The photo clock can still decide from the index after the capture pass scatters the updated rows.
DROP INDEX files_space_feed;
CREATE INDEX files_space_feed ON files(owner_user_id,owner_project_id,created DESC,id DESC)
 INCLUDE (mime,folder_id,trashed) WHERE current AND purpose='user';
