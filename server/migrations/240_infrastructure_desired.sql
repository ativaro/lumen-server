-- Infrastructure app, block 2f. Soll: what is to hold for the systems of a kind or of a group,
-- point by point. Lumen proposes one, the owner confirms it in the browser. Each check reads the
-- Ist of every point and records it; a reading that differs from the last completed check while
-- no plan of Lumen ran at the system is a change that did not come from Lumen. Herstellermeldungen:
-- a vendor's security notice Lumen read and matched to the version it read at a system; preparing
-- the update is a round of plans that each need the owner's yes. Additive: five new tables, no
-- existing row changes.
CREATE TABLE infrastructure_desired (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 -- For every system of this kind, or of this group: exactly one of the two.
 kind text CHECK(kind IN ('virtualization','storage','firewall','switch','server','cloud')),
 group_name text CHECK(length(group_name) BETWEEN 1 AND 40),
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 60),
 points jsonb NOT NULL CHECK(jsonb_typeof(points)='array' AND jsonb_array_length(points) BETWEEN 1 AND 20),
 state text NOT NULL CHECK(state IN ('proposed','confirmed')),
 reason text NOT NULL DEFAULT '' CHECK(length(reason)<=1000),
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 created timestamptz NOT NULL DEFAULT now(),
 confirmed timestamptz,
 CHECK((kind IS NULL)<>(group_name IS NULL)),
 CHECK((state='confirmed')=(confirmed IS NOT NULL))
);
-- One confirmed Soll and one proposal per kind or group.
CREATE UNIQUE INDEX infrastructure_desired_one ON infrastructure_desired(user_id,coalesce(kind,''),lower(coalesce(group_name,'')),state);
ALTER TABLE infrastructure_desired ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_desired ON infrastructure_desired
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_desired TO lumen_app;

-- The Ist of one point at one system as a run read it, with the finding it became.
CREATE TABLE infrastructure_desired_results (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 finding_id uuid REFERENCES infrastructure_findings(id) ON DELETE SET NULL,
 desired text NOT NULL CHECK(length(desired) BETWEEN 1 AND 60),
 point text NOT NULL CHECK(length(point) BETWEEN 1 AND 200),
 holds text NOT NULL CHECK(holds IN ('yes','no','unknown')),
 reading text NOT NULL CHECK(length(reading)<=200),
 -- What the last completed check read, when it differs, and who changed it in between.
 before text CHECK(length(before)<=200),
 before_at timestamptz,
 changed_by text CHECK(changed_by IN ('lumen','other')),
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(task_id,system_id,point)
);
CREATE INDEX infrastructure_desired_results_point ON infrastructure_desired_results(system_id,point,created DESC);
ALTER TABLE infrastructure_desired_results ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_desired_results ON infrastructure_desired_results
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM infrastructure_systems s WHERE s.id=system_id AND s.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_desired_results TO lumen_app;

-- A vendor's notice, once per page Lumen read.
CREATE TABLE infrastructure_advisories (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 url text NOT NULL CHECK(length(url) BETWEEN 9 AND 2048),
 source text NOT NULL CHECK(length(source) BETWEEN 1 AND 200),
 read timestamptz NOT NULL,
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 body text NOT NULL CHECK(length(body)<=4000),
 severity text NOT NULL CHECK(severity IN ('notice','important')),
 -- The versions the vendor names as affected, and the one that fixes it ('' without one).
 affects text NOT NULL CHECK(length(affects) BETWEEN 1 AND 200),
 fixed text NOT NULL DEFAULT '' CHECK(length(fixed)<=80),
 -- „Betrifft mich nicht“: the owner set it aside; it stays so.
 dismissed timestamptz,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,url)
);
ALTER TABLE infrastructure_advisories ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_advisories ON infrastructure_advisories
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_advisories TO lumen_app;

-- The systems a notice fits, with the version read there and the run that read it.
CREATE TABLE infrastructure_advisory_systems (
 id uuid PRIMARY KEY,
 advisory_id uuid NOT NULL REFERENCES infrastructure_advisories(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 version text NOT NULL CHECK(length(version) BETWEEN 1 AND 80),
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(advisory_id,system_id,task_id)
);
CREATE INDEX infrastructure_advisory_systems_system ON infrastructure_advisory_systems(system_id,created DESC);
ALTER TABLE infrastructure_advisory_systems ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_advisory_systems ON infrastructure_advisory_systems
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM infrastructure_systems s WHERE s.id=system_id AND s.user_id=lumen_uid()) AND EXISTS(
 SELECT 1 FROM infrastructure_advisories a WHERE a.id=advisory_id AND a.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_advisory_systems TO lumen_app;

-- A round of plans for the update a notice names.
CREATE TABLE infrastructure_advisory_rounds (
 round_id uuid PRIMARY KEY REFERENCES infrastructure_rounds(id) ON DELETE CASCADE,
 advisory_id uuid NOT NULL REFERENCES infrastructure_advisories(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE
);
ALTER TABLE infrastructure_advisory_rounds ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_advisory_rounds ON infrastructure_advisory_rounds
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND EXISTS(
 SELECT 1 FROM infrastructure_advisories a WHERE a.id=advisory_id AND a.user_id=lumen_uid()));
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_advisory_rounds TO lumen_app;
