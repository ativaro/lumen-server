-- Manual and exhausted one-off schedules have no next automatic start.
ALTER TABLE routines ALTER COLUMN next_run DROP NOT NULL;
