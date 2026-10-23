-- Photos now pages across libraries and formats, beyond the old JPEG/PNG scope index.
CREATE INDEX files_user_feed ON files(created DESC,id DESC)
 WHERE current AND purpose='user';
