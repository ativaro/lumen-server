CREATE TABLE code_service_inputs (
 service_id uuid PRIMARY KEY REFERENCES service_access(id),
 owner_id uuid NOT NULL REFERENCES users(id), service_revision integer NOT NULL,
 token_hash text NOT NULL, revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE code_service_events (
 sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 id uuid NOT NULL UNIQUE, service_id uuid NOT NULL REFERENCES service_access(id),
 owner_id uuid NOT NULL REFERENCES users(id), service_revision integer NOT NULL,
 input_revision integer NOT NULL,
 external_id text NOT NULL CHECK(length(external_id) BETWEEN 1 AND 160),
 event text NOT NULL CHECK(length(event)<=160), payload jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(service_id,service_revision,input_revision,external_id)
);
CREATE INDEX code_service_events_selected ON code_service_events(owner_id,service_id,sequence);
ALTER TABLE code_service_inputs ENABLE ROW LEVEL SECURITY;
ALTER TABLE code_service_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_service_inputs_owner ON code_service_inputs FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
 SELECT 1 FROM service_access s WHERE s.id=service_id AND s.user_id=lumen_uid() AND NOT s.revoked));
CREATE POLICY code_service_events_owner ON code_service_events FOR ALL
 USING(owner_id=lumen_uid() AND lumen_code_account_active())
 WITH CHECK(owner_id=lumen_uid() AND lumen_code_account_active() AND EXISTS(
 SELECT 1 FROM service_access s WHERE s.id=service_id AND s.user_id=lumen_uid() AND NOT s.revoked));
GRANT SELECT,INSERT,UPDATE,DELETE ON code_service_inputs,code_service_events TO lumen_app;
GRANT USAGE ON SEQUENCE code_service_events_sequence_seq TO lumen_app;
