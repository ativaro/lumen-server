ALTER TABLE devices ADD COLUMN disconnected_at timestamptz;
ALTER TABLE devices ADD COLUMN backup_disposition text NOT NULL DEFAULT 'undecided'
 CHECK(backup_disposition IN ('undecided','retain','delete'));
