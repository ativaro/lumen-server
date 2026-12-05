-- „Nur wenn es Neues gibt“: a routine started by a Takt or a schedule may leave out the occurrences for which nothing
-- new arrived since its last run. Additive: no row changes; every saved routine starts as before.
ALTER TABLE routines ADD COLUMN only_new boolean NOT NULL DEFAULT false;
