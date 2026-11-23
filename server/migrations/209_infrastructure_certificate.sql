-- Infrastructure app: the certificate held fast for a system reached over its web interface, as
-- `SHA256:` and the hex digest of the certificate the owner compared. No secret. Additive.
ALTER TABLE infrastructure_systems
 ADD COLUMN pin text CHECK(pin IS NULL OR (pin ~ '^SHA256:[0-9a-f]{64}$' AND service_id IS NOT NULL));
