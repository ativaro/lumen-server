-- The application the server administration registered at a provider (Microsoft), entered in Settings. Sealed with
-- the service key; a complete server setting goes before it. A new table, nothing is converted.
CREATE TABLE provider_apps (provider text PRIMARY KEY, config_cipher text NOT NULL);
-- Sign-ins read it; only the administrative connection writes.
REVOKE ALL ON provider_apps FROM PUBLIC;
GRANT SELECT ON provider_apps TO lumen_app;
