-- Infrastructure app, block 2e. Dauerfreigabe: the owner's yes in advance, in the browser, for many
-- runs of one approved task that changes, bound to exactly the content read (`content`: per system
-- the hash of its part of the task), within a window or for a Störfall, at most so many runs, on the
-- systems chosen, until a day. A run that does not end well takes its way back and leaves it resting
-- until the owner takes it up again; taken back it stays as history. „Weckt dich“: a Störfall at a
-- system or a group the owner marked, that Lumen has not settled in 15 minutes, reaches the owner
-- also in the quiet hours. Additive: two new tables, new columns with defaults, no existing row changes.
CREATE TABLE infrastructure_standing (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 guide text NOT NULL CHECK(length(guide) BETWEEN 1 AND 120),
 note_id uuid NOT NULL,
 systems uuid[] NOT NULL CHECK(cardinality(systems) BETWEEN 1 AND 50),
 content jsonb NOT NULL,
 -- „bei einem Störfall“, or a window: days as in cron (0 = Sunday), from and to as full hours.
 incident boolean NOT NULL DEFAULT false,
 days smallint[] NOT NULL DEFAULT '{}' CHECK(cardinality(days)<=7 AND days<@ARRAY[0,1,2,3,4,5,6]::smallint[]),
 from_hour smallint NOT NULL DEFAULT 0 CHECK(from_hour BETWEEN 0 AND 23),
 to_hour smallint NOT NULL DEFAULT 1 CHECK(to_hour BETWEEN 1 AND 24 AND to_hour>from_hour),
 timezone text NOT NULL DEFAULT 'UTC' CHECK(length(timezone) BETWEEN 1 AND 80),
 most smallint NOT NULL DEFAULT 1 CHECK(most BETWEEN 1 AND 20),
 until timestamptz NOT NULL,
 -- The window the clock opened last, and when the next one begins.
 window_start timestamptz,
 next_start timestamptz,
 granted timestamptz NOT NULL DEFAULT now(),
 granted_name text NOT NULL DEFAULT '' CHECK(length(granted_name)<=200),
 resting timestamptz,
 resting_detail text NOT NULL DEFAULT '' CHECK(length(resting_detail)<=500),
 resumed timestamptz,
 resumed_name text NOT NULL DEFAULT '' CHECK(length(resumed_name)<=200),
 revoked timestamptz,
 revoked_name text NOT NULL DEFAULT '' CHECK(length(revoked_name)<=200),
 CHECK(incident OR cardinality(days)>=1)
);
CREATE UNIQUE INDEX infrastructure_standing_live ON infrastructure_standing(user_id,guide) WHERE revoked IS NULL;
CREATE INDEX infrastructure_standing_due ON infrastructure_standing(next_start) WHERE revoked IS NULL AND NOT incident;
ALTER TABLE infrastructure_standing ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_standing ON infrastructure_standing
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON infrastructure_standing TO lumen_app;

ALTER TABLE infrastructure_proposals ADD COLUMN standing_id uuid REFERENCES infrastructure_standing(id) ON DELETE SET NULL;
ALTER TABLE infrastructure_rounds ADD COLUMN standing_id uuid REFERENCES infrastructure_standing(id) ON DELETE CASCADE;

-- „Weckt dich“, set by the owner per system or per group; off unless set.
ALTER TABLE infrastructure_systems ADD COLUMN wake boolean NOT NULL DEFAULT false;
CREATE TABLE infrastructure_wake_groups (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 40),
 PRIMARY KEY(user_id,name)
);
ALTER TABLE infrastructure_wake_groups ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_wake_groups ON infrastructure_wake_groups
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON infrastructure_wake_groups TO lumen_app;
-- When a Störfall woke its owner, once.
ALTER TABLE infrastructure_incidents ADD COLUMN woken timestamptz;
