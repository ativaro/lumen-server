CREATE TABLE inbox_handoff_receipts (
 owner_id uuid NOT NULL REFERENCES users(id),
 operation_id uuid NOT NULL,
 message_id uuid NOT NULL REFERENCES inbox_message_states(id),
 fingerprint text NOT NULL,
 result jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_id,operation_id)
);
ALTER TABLE inbox_handoff_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_handoff_private ON inbox_handoff_receipts FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT ON inbox_handoff_receipts TO lumen_app;
