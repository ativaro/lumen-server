-- Infrastructure app: a part of the inventory is a system (a device, a host, a storage system) or
-- a service a system provides (a share, an export, a bucket, a mount). Additive; what was read
-- before counts as a system until its system is read in again.
ALTER TABLE infrastructure_objects ADD COLUMN role text NOT NULL DEFAULT 'system'
 CHECK(role IN ('system','service'));
