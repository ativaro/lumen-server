-- Only additional origins. The installation is always valid and is the default main address.
CREATE TABLE server_addresses (
 address text PRIMARY KEY CHECK (address ~ '^https?://[^/?#@*[:space:]]+$'),
 main boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now(),
 created_by uuid REFERENCES users(id)
);
CREATE UNIQUE INDEX server_addresses_main ON server_addresses (main) WHERE main;
GRANT SELECT ON server_addresses TO lumen_app;
