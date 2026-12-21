-- A routine, a wake and a clock of the Code app start as often as every minute: the least gap of fifteen minutes between
-- two starts is gone, and with it the check of the column. Additive: one check loosened; no row changes.
ALTER TABLE routines
 DROP CONSTRAINT routines_interval_minutes_check,
 ADD CONSTRAINT routines_interval_minutes_check CHECK(interval_minutes>=1);
