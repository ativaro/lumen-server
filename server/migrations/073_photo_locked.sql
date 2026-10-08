ALTER TABLE files DROP CONSTRAINT files_purpose_check;
ALTER TABLE files ADD CONSTRAINT files_purpose_check
 CHECK(purpose IN ('user','context','note_asset','task_result','photo_preview','photo_locked'));
CREATE TABLE photo_locks (
 id uuid PRIMARY KEY, user_id uuid NOT NULL UNIQUE REFERENCES users(id),
 workspace_id uuid NOT NULL REFERENCES workspaces(id),
 recovery jsonb NOT NULL, passkey jsonb NOT NULL,
 revision integer NOT NULL DEFAULT 1, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE photo_locked_assets (
 id uuid PRIMARY KEY REFERENCES files(id),
 lock_id uuid NOT NULL REFERENCES photo_locks(id),
 user_id uuid NOT NULL REFERENCES users(id),
 header_size integer NOT NULL CHECK(header_size BETWEEN 56 AND 278552),
 trashed boolean NOT NULL DEFAULT false, revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX photo_locked_feed ON photo_locked_assets(user_id,trashed,created DESC,id DESC);
ALTER TABLE photo_locks ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_locked_assets ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_rows ON photo_locks USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
CREATE POLICY own_rows ON photo_locked_assets USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON photo_locks,photo_locked_assets TO lumen_app;
