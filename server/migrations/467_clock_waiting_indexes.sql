-- Two lookups of the clock (rust/src/acts.rs `tidy`, every ten seconds) read far more than they are about once steps
-- and notices pile up. Measured with 500,000 steps and 1,500,000 notices: the held steps of stopped runs took 7 ms
-- (25 ms with more stopped runs), with the index 1 to 3 ms; the counts that are said once more read all notices
-- (37 to 46 ms), with the index 0.4 ms. Only indexes; nothing is rewritten.
CREATE INDEX acts_proposed ON acts(task_id) WHERE state='proposed';
CREATE INDEX notifications_again ON notifications(id) WHERE NOT resolved AND jsonb_exists(origin,'again');
