-- Immutable source evidence is external; this table stores only its account-bound receipt.
CREATE TABLE note_imports (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 document_id uuid PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
 source_id uuid NOT NULL,
 sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'),
 manifest_file_id uuid NOT NULL REFERENCES files(id),
 imported_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE note_imports ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_note_imports ON note_imports FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON note_imports TO lumen_app;
