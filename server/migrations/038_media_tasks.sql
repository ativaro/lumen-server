ALTER TABLE tasks ADD COLUMN media_file uuid REFERENCES files(id);
ALTER TABLE tasks ADD COLUMN speech_language text NOT NULL DEFAULT 'auto';
