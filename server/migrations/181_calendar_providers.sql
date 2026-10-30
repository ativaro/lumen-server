ALTER TABLE calendar_accounts ALTER COLUMN target_id DROP NOT NULL;
ALTER TABLE calendar_accounts ADD COLUMN provider text NOT NULL DEFAULT '' CHECK(provider IN ('','google','microsoft'));
ALTER TABLE calendar_accounts ADD COLUMN oauth_subject text NOT NULL DEFAULT '';
ALTER TABLE calendar_accounts ADD COLUMN address text NOT NULL DEFAULT '';
ALTER TABLE calendar_accounts ADD CHECK((provider='' AND target_id IS NOT NULL) OR (provider<>'' AND target_id IS NULL));
CREATE UNIQUE INDEX calendar_provider_identity ON calendar_accounts(user_id,provider,oauth_subject) WHERE provider<>'' AND NOT revoked;
CREATE TABLE calendar_oauth_tokens(account_id uuid PRIMARY KEY REFERENCES calendar_accounts(id),user_id uuid NOT NULL REFERENCES users(id),config_cipher text NOT NULL);
ALTER TABLE calendar_oauth_tokens ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_oauth_token_private ON calendar_oauth_tokens FOR ALL USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON calendar_oauth_tokens TO lumen_app;

CREATE TABLE calendar_external_collections(
 id uuid PRIMARY KEY, account_id uuid NOT NULL REFERENCES calendar_accounts(id),user_id uuid NOT NULL REFERENCES users(id),
 path text NOT NULL,title text NOT NULL,writable boolean NOT NULL DEFAULT false,active boolean NOT NULL DEFAULT true,
 account_revision integer NOT NULL,updated timestamptz NOT NULL DEFAULT now(),UNIQUE(account_id,path)
);
ALTER TABLE calendar_external_collections ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_external_collection_private ON calendar_external_collections FOR ALL USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON calendar_external_collections TO lumen_app;
CREATE TABLE calendar_external_refs(
 id uuid PRIMARY KEY,collection_id uuid NOT NULL REFERENCES calendar_external_collections(id),user_id uuid NOT NULL REFERENCES users(id),
 source_path text NOT NULL,occurrence text NOT NULL DEFAULT '',day date NOT NULL,UNIQUE(collection_id,source_path,occurrence)
);
ALTER TABLE calendar_external_refs ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_external_ref_private ON calendar_external_refs FOR ALL USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON calendar_external_refs TO lumen_app;
