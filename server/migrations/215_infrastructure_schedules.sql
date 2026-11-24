-- Infrastructure app: a task (an approved guide by its name) runs on chosen systems on a schedule.
-- The clock starts the same task the owner starts by hand. Additive: one personal table.
CREATE TABLE infrastructure_schedules (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 guide text NOT NULL CHECK(length(guide) BETWEEN 1 AND 120),
 systems uuid[] NOT NULL CHECK(cardinality(systems) BETWEEN 1 AND 50),
 every text NOT NULL CHECK(every IN ('daily','weekly','monthly')),
 timezone text NOT NULL CHECK(length(timezone) BETWEEN 1 AND 80),
 next_run timestamptz NOT NULL,
 last_task uuid REFERENCES tasks(id) ON DELETE SET NULL,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,guide)
);
CREATE INDEX infrastructure_schedules_due ON infrastructure_schedules(next_run);
ALTER TABLE infrastructure_schedules ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_schedules ON infrastructure_schedules
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_schedules TO lumen_app;
