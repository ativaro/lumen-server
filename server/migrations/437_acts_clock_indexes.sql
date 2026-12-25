-- The clock cleans up every ten seconds (rust/src/acts.rs `tidy`): both lookups stay on the few rows they are about,
-- however many steps and notices pile up over the years. Only indexes; nothing is rewritten.
CREATE INDEX acts_running ON acts(created) WHERE state IN ('executing','undoing');
CREATE INDEX notifications_open_decision ON notifications(user_id,source_key) WHERE kind='decision' AND NOT resolved;
