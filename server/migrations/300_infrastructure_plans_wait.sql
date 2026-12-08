-- A change plan waits for the yes as long as every run that waits for the person (seven days,
-- `service_calls::RUN_WAITS_DAYS`), no longer 15 minutes. Only the default for new proposals;
-- existing rows keep the time they have.
ALTER TABLE infrastructure_proposals ALTER COLUMN expires SET DEFAULT now()+interval '7 days';
