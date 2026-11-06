-- The default Drive page filters the personal owner and sorts by recency.
CREATE INDEX files_drive_recent ON files(((data_owner).user_id),updated DESC,id)
WHERE current AND purpose='user';
