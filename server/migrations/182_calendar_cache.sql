ALTER TABLE calendar_external_collections ADD COLUMN content_revision bigint NOT NULL DEFAULT 1;
ALTER TABLE calendar_external_collections ADD COLUMN rights_known boolean NOT NULL DEFAULT false;
CREATE TABLE calendar_external_ranges(
 collection_id uuid NOT NULL REFERENCES calendar_external_collections(id),user_id uuid NOT NULL REFERENCES users(id),
 start_date date NOT NULL,end_date date NOT NULL,timezone text NOT NULL,account_revision integer NOT NULL,
 config_cipher text NOT NULL,sha256 text NOT NULL,bytes integer NOT NULL CHECK(bytes BETWEEN 0 AND 12582912),
 refreshed_at timestamptz NOT NULL DEFAULT now(),requested_at timestamptz NOT NULL DEFAULT now(),
 refresh_after timestamptz NOT NULL DEFAULT now()+interval '1 minute',last_error text NOT NULL DEFAULT '',
 PRIMARY KEY(collection_id,start_date,end_date,timezone),CHECK(end_date>start_date AND end_date-start_date<=90)
);
ALTER TABLE calendar_external_ranges ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_external_range_private ON calendar_external_ranges FOR ALL USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON calendar_external_ranges TO lumen_app;
CREATE INDEX calendar_external_range_due ON calendar_external_ranges(refresh_after);
