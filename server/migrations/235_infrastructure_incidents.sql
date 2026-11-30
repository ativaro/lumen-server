-- Infrastructure app, block 2c. Störfälle: a value beyond a Schwelle that is set to open one, or
-- an event a system sends, opens a Störfall. It has a Zeitleiste the server and Lumen keep while
-- Lumen reads, proposes and the owner says yes; the owner closes it, and Lumen writes a report
-- from the Zeitleiste into Notes. Changing still needs the owner's yes to a plan. Additive: four
-- new tables, no existing row changes.
CREATE TABLE infrastructure_incidents (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 state text NOT NULL DEFAULT 'open' CHECK(state IN ('open','closed')),
 -- The Schwelle that opened it; a breach of the same Schwelle at another system of its group joins it.
 threshold_id uuid REFERENCES infrastructure_thresholds(id) ON DELETE SET NULL,
 systems uuid[] NOT NULL CHECK(cardinality(systems) BETWEEN 1 AND 50),
 -- The runs of Lumen for it; every later turn of their conversations belongs to it too.
 tasks uuid[] NOT NULL DEFAULT '{}' CHECK(cardinality(tasks)<=50),
 urgency text NOT NULL CHECK(urgency IN ('notice','important','urgent')),
 opened timestamptz NOT NULL DEFAULT now(),
 closed timestamptz,
 closed_name text NOT NULL DEFAULT '' CHECK(length(closed_name)<=200),
 report_task uuid REFERENCES tasks(id) ON DELETE SET NULL,
 note_id uuid REFERENCES documents(id) ON DELETE SET NULL,
 CHECK((state='closed')=(closed IS NOT NULL))
);
CREATE UNIQUE INDEX infrastructure_incidents_open_threshold ON infrastructure_incidents(threshold_id) WHERE state='open';
CREATE INDEX infrastructure_incidents_recent ON infrastructure_incidents(user_id,opened DESC);
ALTER TABLE infrastructure_incidents ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_incidents ON infrastructure_incidents
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_incidents TO lumen_app;

CREATE TABLE infrastructure_incident_entries (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 incident_id uuid NOT NULL REFERENCES infrastructure_incidents(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 at timestamptz NOT NULL DEFAULT clock_timestamp(),
 kind text NOT NULL CHECK(kind IN ('event','metric','incident','reads','memory','limits','changes','yes','check','notice')),
 text text NOT NULL CHECK(length(text) BETWEEN 1 AND 1000),
 mark text CHECK(mark IN ('ok','bad')),
 -- What it stems from (a tool call, a proposal step), so that a repeated call adds nothing.
 source text CHECK(length(source)<=200),
 UNIQUE(incident_id,source)
);
CREATE INDEX infrastructure_incident_entries_order ON infrastructure_incident_entries(incident_id,at,id);
ALTER TABLE infrastructure_incident_entries ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_incident_entries ON infrastructure_incident_entries
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON infrastructure_incident_entries TO lumen_app;

-- „Was dann?“ of a Schwelle: a row here opens a Störfall; without one the breach is only said.
CREATE TABLE infrastructure_threshold_incidents (
 threshold_id uuid PRIMARY KEY REFERENCES infrastructure_thresholds(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE
);
ALTER TABLE infrastructure_threshold_incidents ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_threshold_incidents ON infrastructure_threshold_incidents
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON infrastructure_threshold_incidents TO lumen_app;

-- The bearer key a system sends its events with. Only its SHA-256 is stored.
CREATE TABLE infrastructure_event_inputs (
 system_id uuid PRIMARY KEY REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 token_hash text NOT NULL CHECK(length(token_hash)=64),
 created timestamptz NOT NULL DEFAULT now(),
 last_at timestamptz,
 last_event text NOT NULL DEFAULT '' CHECK(length(last_event)<=160)
);
ALTER TABLE infrastructure_event_inputs ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_event_inputs ON infrastructure_event_inputs
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_event_inputs TO lumen_app;
