-- Infrastructure app, block 2a. Groups: a system may stand in up to eight groups the owner names;
-- the inventory and a check can take a whole group. The operation of a system itself, read after
-- an action at the system (a device restarting itself). A check of a group keeps the systems it
-- was for. Additive: every existing system is in no group, its operation unknown; existing checks
-- keep their meaning (one system, or all).
ALTER TABLE infrastructure_systems
 ADD COLUMN groups text[] NOT NULL DEFAULT '{}' CHECK(cardinality(groups)<=8),
 ADD COLUMN operation text NOT NULL DEFAULT 'unknown' CHECK(operation IN ('running','stopped','unknown'));
ALTER TABLE infrastructure_tasks
 ADD COLUMN systems uuid[] NOT NULL DEFAULT '{}' CHECK(cardinality(systems)<=200);
