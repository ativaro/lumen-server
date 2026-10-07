ALTER TABLE routines ADD COLUMN quiet_start integer NOT NULL DEFAULT 22 CHECK(quiet_start BETWEEN 0 AND 23);
ALTER TABLE routines ADD COLUMN quiet_end integer NOT NULL DEFAULT 7 CHECK(quiet_end BETWEEN 0 AND 23);
