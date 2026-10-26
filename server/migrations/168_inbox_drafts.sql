ALTER TABLE mail_drafts ADD COLUMN details jsonb NOT NULL DEFAULT '{}';
ALTER TABLE mail_drafts ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE mail_drafts ADD COLUMN scheduled_at timestamptz;
ALTER TABLE mail_drafts ADD COLUMN approved_revision integer;
ALTER TABLE mail_drafts ADD COLUMN account_revision integer;
ALTER TABLE mail_drafts ADD COLUMN detail text NOT NULL DEFAULT '';
ALTER TABLE mail_drafts DROP CONSTRAINT mail_drafts_state_check;
ALTER TABLE mail_drafts ADD CONSTRAINT mail_drafts_state_check
 CHECK(state IN ('pending','scheduled','sending','accepted','uncertain','declined'));
GRANT UPDATE(recipients,subject,body,details,revision,scheduled_at,approved_revision,account_revision,expires,detail)
 ON mail_drafts TO lumen_app;
CREATE INDEX inbox_scheduled_mail ON mail_drafts(scheduled_at) WHERE state='scheduled';
