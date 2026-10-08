ALTER TABLE documents ADD COLUMN memory_meta jsonb NOT NULL DEFAULT '{}'
 CHECK(jsonb_typeof(memory_meta)='object');

CREATE TABLE memory_operations (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 operation_id uuid NOT NULL,
 document_id uuid NOT NULL,
 request_hash text NOT NULL,
 applied boolean,
 revision integer,
 PRIMARY KEY(user_id,operation_id)
);
ALTER TABLE memory_operations ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_memory_operations ON memory_operations FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON memory_operations TO lumen_app;
