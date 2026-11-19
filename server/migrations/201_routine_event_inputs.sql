-- The bearer key of a routine's external event start. Only its SHA-256 is stored; the owner is the routine's.
CREATE TABLE routine_event_inputs (
 routine_id uuid PRIMARY KEY REFERENCES routines(id) ON DELETE CASCADE,
 token_hash text NOT NULL CHECK(length(token_hash)=64),
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE routine_event_inputs ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_routine_event_inputs ON routine_event_inputs FOR ALL
 USING(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()))
 WITH CHECK(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON routine_event_inputs TO lumen_app;
