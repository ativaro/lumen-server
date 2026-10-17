CREATE TABLE code_app_drafts (
 entry_id uuid PRIMARY KEY REFERENCES code_library(id) ON DELETE CASCADE,
 owner_id uuid NOT NULL REFERENCES users(id),
 revision integer NOT NULL DEFAULT 1 CHECK(revision>0),
 base_revision integer NOT NULL CHECK(base_revision>0),
 value jsonb NOT NULL,
 request text NOT NULL DEFAULT '' CHECK(length(request)<=20000),
 changes jsonb NOT NULL DEFAULT '[]',
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE code_app_drafts ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_app_drafts_private ON code_app_drafts FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
   SELECT 1 FROM code_library e WHERE e.id=entry_id AND e.owner_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON code_app_drafts TO lumen_app;
