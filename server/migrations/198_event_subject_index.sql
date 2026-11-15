-- Event lookups by subject: payload->>'id' and payload->>'family' are not leakproof, so under
-- row security PostgreSQL evaluated every visible-row policy for each event before it could
-- compare them (13,659 rows checked for 30 task events on Staging). Plain text columns compare
-- with the leakproof texteq and use an index; the policies then run only on the matches.
ALTER TABLE events
  ADD COLUMN subject text GENERATED ALWAYS AS (payload->>'id') STORED,
  ADD COLUMN family text GENERATED ALWAYS AS (payload->>'family') STORED;
CREATE INDEX events_subject ON events (subject, id);
CREATE INDEX events_family ON events (family, id);
