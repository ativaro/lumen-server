-- Keep search features on the same row, under the same policies and deletion rules.
-- NULL words means unread. An empty string means no text was found.
ALTER TABLE photo_analysis
 ADD COLUMN vector bytea CHECK (octet_length(vector) = 772),
 ADD COLUMN vector_model text,
 ADD CONSTRAINT photo_analysis_vector_pair CHECK ((vector IS NULL) = (vector_model IS NULL)),
 ADD COLUMN words text,
 ADD COLUMN words_search tsvector GENERATED ALWAYS AS (to_tsvector('simple', coalesce(words, ''))) STORED;

CREATE INDEX photo_analysis_missing_vector ON photo_analysis(data_owner, file_id) WHERE vector IS NULL;
CREATE INDEX photo_analysis_missing_words ON photo_analysis(data_owner, file_id) WHERE words IS NULL AND vector IS NOT NULL;

-- The map, the gallery and the assistant all use the same tenth-degree cells.
ALTER TABLE photos ADD COLUMN cell text GENERATED ALWAYS AS (
 CASE WHEN jsonb_typeof(metadata->'latitude')='number' AND jsonb_typeof(metadata->'longitude')='number'
 THEN CASE WHEN (metadata->>'latitude')::numeric BETWEEN -90 AND 90 AND (metadata->>'longitude')::numeric BETWEEN -180 AND 180
 THEN floor((metadata->>'latitude')::numeric*10)::int::text||':'||floor((metadata->>'longitude')::numeric*10)::int::text END END
) STORED;
CREATE INDEX photos_owner_cell ON photos(owner_user_id, owner_project_id, cell) INCLUDE (data_owner) WHERE cell IS NOT NULL;
