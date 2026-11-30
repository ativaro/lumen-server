-- Infrastructure app, block 2b. Messwerte: Lumen names a reading line of a system (a line of an
-- approved task, or one read freely over its Lesezugang) and where in its output the value
-- stands; the server sends it on its own every few minutes and keeps the values with their
-- history. Older values are condensed: single values for two days, hours for 30 days, days for
-- 400 days. A Schwelle holds for a Messwert of one system or, by its name, for every system of a
-- group; Lumen proposes one, the owner sets it. A value beyond the Schwelle that holds is a
-- breach: one notice and one run of Lumen, until the value is back. A round over several systems
-- (a check of a group or of all, patching, a guide on several systems, also by a schedule) is one
-- task per system, one after the other, and a Zusammenschau at the end. Additive: four new
-- tables, no existing row changes.
CREATE TABLE infrastructure_metrics (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 60),
 unit text NOT NULL DEFAULT '' CHECK(length(unit)<=20),
 command text NOT NULL CHECK(length(command) BETWEEN 1 AND 1000),
 placeholders jsonb NOT NULL DEFAULT '{}',
 pick jsonb NOT NULL DEFAULT '{}',
 every integer NOT NULL DEFAULT 5 CHECK(every BETWEEN 5 AND 1440),
 next_run timestamptz NOT NULL DEFAULT now(),
 last jsonb,
 breach jsonb,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(system_id,name)
);
CREATE INDEX infrastructure_metrics_due ON infrastructure_metrics(next_run);
ALTER TABLE infrastructure_metrics ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_metrics ON infrastructure_metrics
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_metrics TO lumen_app;

CREATE TABLE infrastructure_samples (
 metric_id uuid NOT NULL REFERENCES infrastructure_metrics(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 span text NOT NULL CHECK(span IN ('raw','hour','day')),
 at timestamptz NOT NULL,
 value double precision NOT NULL,
 low double precision NOT NULL,
 high double precision NOT NULL,
 count integer NOT NULL DEFAULT 1 CHECK(count>=1),
 PRIMARY KEY(metric_id,span,at)
);
ALTER TABLE infrastructure_samples ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_samples ON infrastructure_samples
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_samples TO lumen_app;

CREATE TABLE infrastructure_thresholds (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 group_name text CHECK(length(group_name) BETWEEN 1 AND 40),
 metric text NOT NULL CHECK(length(metric) BETWEEN 1 AND 60),
 above boolean NOT NULL,
 value double precision NOT NULL,
 urgency text NOT NULL CHECK(urgency IN ('notice','important','urgent')),
 state text NOT NULL CHECK(state IN ('proposed','set')),
 reason text NOT NULL DEFAULT '' CHECK(length(reason)<=500),
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 created timestamptz NOT NULL DEFAULT now(),
 CHECK((system_id IS NULL)<>(group_name IS NULL))
);
CREATE UNIQUE INDEX infrastructure_thresholds_one ON infrastructure_thresholds(user_id,coalesce(system_id::text,''),lower(coalesce(group_name,'')),lower(metric),state);
ALTER TABLE infrastructure_thresholds ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_thresholds ON infrastructure_thresholds
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_thresholds TO lumen_app;

-- A round over several systems: a check (of the group `group_name`, or of all systems), patching
-- all that may be changed, or the guide `guide` on the systems chosen, by the owner or by the
-- schedule `schedule_id`. `systems` waits, in its order; `tasks` holds the run of each system that
-- has begun, `summary` the Zusammenschau.
CREATE TABLE infrastructure_rounds (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK(kind IN ('check','patch','guide')),
 group_name text CHECK(length(group_name) BETWEEN 1 AND 40),
 guide text CHECK(length(guide) BETWEEN 1 AND 120),
 schedule_id uuid REFERENCES infrastructure_schedules(id) ON DELETE CASCADE,
 systems uuid[] NOT NULL DEFAULT '{}',
 tasks uuid[] NOT NULL DEFAULT '{}',
 summary uuid REFERENCES tasks(id) ON DELETE SET NULL,
 created timestamptz NOT NULL DEFAULT now(),
 ended timestamptz,
 CHECK((kind='guide')=(guide IS NOT NULL))
);
CREATE INDEX infrastructure_rounds_open ON infrastructure_rounds(created) WHERE ended IS NULL;
ALTER TABLE infrastructure_rounds ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_rounds ON infrastructure_rounds
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_rounds TO lumen_app;
