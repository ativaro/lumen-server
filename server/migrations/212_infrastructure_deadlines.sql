-- Infrastructure app: the day on which something ends (a certificate, a domain, a licence, warranty,
-- the vendor's support), kept with the part or the record it belongs to. Additive.
ALTER TABLE infrastructure_objects ADD COLUMN due date;
ALTER TABLE infrastructure_findings ADD COLUMN due date;
CREATE INDEX infrastructure_objects_due ON infrastructure_objects(user_id,due) WHERE due IS NOT NULL;
