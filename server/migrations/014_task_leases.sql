ALTER TABLE tasks ADD COLUMN lease_until timestamptz;
UPDATE tasks SET lease_until=now()+interval '10 minutes' WHERE state='running';
