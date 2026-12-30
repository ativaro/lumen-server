-- These are historical source IDs. Deleting a source must neither change a signed
-- desktop input nor make a copy look like a file of the author's own origin.
ALTER TABLE tasks DROP CONSTRAINT tasks_media_file_fkey,
    DROP CONSTRAINT tasks_artifact_id_fkey,
    ADD CONSTRAINT tasks_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES files(id) ON DELETE SET NULL;
ALTER TABLE files DROP CONSTRAINT files_saved_from_fkey;

-- Resolve previews and surviving copies once, then check each referencing FK by key.
CREATE INDEX files_derivatives ON files(saved_from) WHERE saved_from IS NOT NULL;
CREATE INDEX photos_thumbnail_file ON photos(thumbnail_id) WHERE thumbnail_id IS NOT NULL;
CREATE INDEX photos_preview_file ON photos(preview_id) WHERE preview_id IS NOT NULL;
CREATE INDEX album_item_source ON photo_album_items(source_id);
-- Never scan the whole library for every queued object, or sort the entire backlog per tick.
CREATE INDEX files_stored_object ON files(storage_target,coalesce(storage_key,id::text));
CREATE INDEX storage_gc_oldest ON storage_gc(created);
