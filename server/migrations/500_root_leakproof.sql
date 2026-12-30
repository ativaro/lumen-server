-- The run a task belongs to is found by its key again. Under row security a condition with a function that might give
-- its arguments away is checked only once a row was read and allowed, so `r.id=lumen_root(t.id)` read every task of the
-- server, for each task `t`. This function answers with an id or nothing, says nothing else and raises nothing.
ALTER FUNCTION lumen_root(uuid) LEAKPROOF;
