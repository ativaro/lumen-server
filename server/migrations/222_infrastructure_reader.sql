-- Infrastructure app: a „Lesezugang“ of a system, an access that can only read. Through it Lumen
-- reads without an approved line: over SSH with an account that is not root and cannot use sudo
-- without a password (the server checks both), over a web interface with a service access the
-- person declares as reading only (only GET and HEAD go out). It is the system's own access or a
-- second one beside it; nothing that changes ever goes through it. No secret is stored here.
-- SSH: {"access":"infra-…","hostname":…,"port":…,"user":…,"fingerprint":…,"public_key":…,"uid":…,"at":…}
-- Web interface: {"service_id":"…","at":…}
-- Additive: existing systems keep no Lesezugang and stay as they are.
ALTER TABLE infrastructure_systems ADD COLUMN reader jsonb;
