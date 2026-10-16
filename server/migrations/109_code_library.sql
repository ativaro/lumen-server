-- Account-owned reusable definitions. Project links never confer resource rights.
CREATE TABLE code_library (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 owner_id uuid NOT NULL REFERENCES users(id),
 kind text NOT NULL CHECK(kind IN ('app','tool','automation','code')),
 title text NOT NULL CHECK(length(btrim(title)) BETWEEN 1 AND 160),
 description text NOT NULL DEFAULT '' CHECK(length(description)<=2000),
 definition jsonb NOT NULL DEFAULT '{}',
 project_id uuid REFERENCES project_collections(id) ON DELETE SET NULL,
 favorite boolean NOT NULL DEFAULT false,
 archived boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 last_used timestamptz,
 last_task uuid REFERENCES tasks(id) ON DELETE SET NULL
);
CREATE INDEX code_library_owner ON code_library(owner_id,archived,updated DESC);
ALTER TABLE code_library ENABLE ROW LEVEL SECURITY;
CREATE FUNCTION lumen_code_account_active() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$ SELECT EXISTS(SELECT 1 FROM users WHERE id=lumen_uid() AND active) $$;
REVOKE ALL ON FUNCTION lumen_code_account_active() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_code_account_active() TO lumen_app;
CREATE POLICY code_library_private ON code_library FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active());
GRANT SELECT,INSERT,UPDATE ON code_library TO lumen_app;
