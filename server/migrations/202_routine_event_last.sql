-- What the last authenticated event of a routine did, for the owner's setup and status view. The events are not kept.
ALTER TABLE routine_event_inputs
 ADD COLUMN last_at timestamptz,
 ADD COLUMN last_event text NOT NULL DEFAULT '' CHECK(length(last_event)<=160),
 ADD COLUMN last_outcome text NOT NULL DEFAULT '' CHECK(length(last_outcome)<=20);
