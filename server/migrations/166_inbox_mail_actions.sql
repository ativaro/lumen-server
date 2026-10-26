CREATE TABLE inbox_mail_operations (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 request_hash text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','accepted','rejected','uncertain')),
 results jsonb NOT NULL DEFAULT '[]',
 detail text NOT NULL DEFAULT '',
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_mail_operations ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_mail_operation_owner ON inbox_mail_operations FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT ON inbox_mail_operations TO lumen_app;
GRANT UPDATE(state,results,detail,updated) ON inbox_mail_operations TO lumen_app;
CREATE INDEX inbox_mail_operation_list ON inbox_mail_operations(owner_id,created DESC);
