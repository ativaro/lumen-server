CREATE TABLE note_receipts (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 operation_id uuid NOT NULL,
 fingerprint text NOT NULL,
 document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 PRIMARY KEY(user_id,operation_id)
);
ALTER TABLE note_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_receipts ON note_receipts FOR ALL USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON note_receipts TO lumen_app;
