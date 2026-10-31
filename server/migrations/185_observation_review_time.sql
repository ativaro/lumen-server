ALTER TABLE routines ADD COLUMN next_review_at timestamptz;
ALTER TABLE tasks ADD COLUMN watch_review_at timestamptz;
