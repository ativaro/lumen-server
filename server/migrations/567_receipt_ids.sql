-- Deleting for good finds what runs and steps kept of a thing by the ids they name (`rust/src/purge/receipts.rs`).
-- An index over those ids: reading every receipt does not fit into one statement on a long used installation.
CREATE FUNCTION public.lumen_named_ids(a jsonb, b jsonb, c jsonb, d jsonb, e jsonb) RETURNS uuid[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE COST 10000 SET search_path = pg_catalog, pg_temp AS $$
 SELECT ARRAY(SELECT DISTINCT m[1]::uuid FROM regexp_matches(
   coalesce(a::text,'')||' '||coalesce(b::text,'')||' '||coalesce(c::text,'')||' '||coalesce(d::text,'')||' '||coalesce(e::text,''),
   '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}','g') m)
$$;
GRANT EXECUTE ON FUNCTION public.lumen_named_ids(jsonb,jsonb,jsonb,jsonb,jsonb) TO lumen_app;
CREATE INDEX assistant_tool_named ON assistant_tool_calls
    USING gin (lumen_named_ids(arguments,result,sources,confirmation,source_revisions));
CREATE INDEX acts_named ON acts USING gin (lumen_named_ids(step,undo,result,names,why));

-- Mails gone at the provider that Lumen still has to forget (`purge/mail.rs`): written before they are removed there,
-- so that a failure or a lost connection is made up for later.
CREATE TABLE mail_purge_due (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 account_id uuid NOT NULL,
 folder text NOT NULL,
 validity bigint NOT NULL,
 uids bigint[] NOT NULL,
 -- Proven not to be at the provider; else the folder's next listing says which of them are gone.
 gone boolean NOT NULL DEFAULT false,
 -- Lumen's rows of these mails are gone; what runs and steps kept of them is still to be emptied.
 messages uuid[],
 -- Failed attempts to make it up: a note that keeps failing waits behind the others.
 tries integer NOT NULL DEFAULT 0,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE mail_purge_due ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_mail_purge ON mail_purge_due USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON mail_purge_due TO lumen_app;
