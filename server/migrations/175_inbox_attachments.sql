CREATE TABLE inbox_draft_attachments (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 draft_id uuid NOT NULL REFERENCES mail_drafts(id),
 name text NOT NULL,
 size bigint NOT NULL CHECK(size>=0),
 sha256 text NOT NULL,
 target_id text NOT NULL REFERENCES storage_targets(id),
 object_key text NOT NULL UNIQUE,
 ready boolean NOT NULL DEFAULT false,
 removed boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_draft_attachments ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_draft_attachment_private ON inbox_draft_attachments FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid()
   AND EXISTS(SELECT 1 FROM mail_drafts d WHERE d.id=draft_id AND d.user_id=lumen_uid()));
GRANT SELECT,INSERT ON inbox_draft_attachments TO lumen_app;
GRANT UPDATE(ready,removed) ON inbox_draft_attachments TO lumen_app;
ALTER TABLE mail_drafts ADD COLUMN approved_device uuid REFERENCES devices(id);
ALTER TABLE mail_drafts ADD COLUMN approved_device_revision integer;
ALTER TABLE mail_drafts DROP CONSTRAINT mail_drafts_state_check;
ALTER TABLE mail_drafts ADD CONSTRAINT mail_drafts_state_check
 CHECK(state IN ('pending','queued','scheduled','sending','accepted','uncertain','declined'));
GRANT UPDATE(approved_device,approved_device_revision) ON mail_drafts TO lumen_app;
