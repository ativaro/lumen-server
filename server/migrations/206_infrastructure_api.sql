-- Infrastructure app, step 3 (still read only). Additive: a system can also be reached over the
-- web interface of one of the owner's stored service accesses. No secret is stored here; the
-- credential stays in that service access. Exactly one way per system.
ALTER TABLE infrastructure_systems
 ADD COLUMN service_id uuid REFERENCES service_access(id) ON DELETE CASCADE,
 DROP CONSTRAINT infrastructure_systems_access,
 ADD CONSTRAINT infrastructure_systems_access CHECK(num_nonnulls(connection_id,ssh,service_id)=1),
 ADD CONSTRAINT infrastructure_systems_service UNIQUE(user_id,service_id);
