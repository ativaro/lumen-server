-- "Is this picture already in the library?" is asked before every uploaded file: by its sum, within one person's files.
CREATE INDEX files_space_sha ON files(owner_user_id,sha256) WHERE current AND purpose='user';
-- And every begin looks for the transfer of the same request. Finished ones stay, so this grew with every file ever sent.
CREATE INDEX drive_uploads_request ON drive_uploads(user_id,device_id,(metadata->>'request_id'));
