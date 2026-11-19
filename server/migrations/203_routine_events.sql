-- The authenticated events a routine received and what each did, for the owner's view. Seven days, at most 200 a routine.
CREATE TABLE routine_events (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 routine_id uuid NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
 at timestamptz NOT NULL DEFAULT now(),
 event text NOT NULL CHECK(length(event)<=160),
 outcome text NOT NULL CHECK(length(outcome)<=20),
 data jsonb,
 task_id uuid
);
CREATE INDEX routine_events_recent ON routine_events(routine_id,id DESC);
ALTER TABLE routine_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_routine_events ON routine_events FOR ALL
 USING(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()))
 WITH CHECK(EXISTS(SELECT 1 FROM routines r WHERE r.id=routine_id AND r.user_id=lumen_uid()));
GRANT SELECT,INSERT,DELETE ON routine_events TO lumen_app;
GRANT USAGE ON SEQUENCE routine_events_id_seq TO lumen_app;
