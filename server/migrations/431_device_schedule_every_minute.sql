-- A schedule of devices starts as often as every minute, like a routine (430): the least gap of fifteen minutes is gone;
-- the end of one year stays. Additive: one check loosened; no row changes.
ALTER TABLE device_schedules
 DROP CONSTRAINT device_schedules_interval_minutes_check,
 ADD CONSTRAINT device_schedules_interval_minutes_check CHECK(interval_minutes BETWEEN 1 AND 525600);
