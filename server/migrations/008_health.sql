CREATE TABLE service_health(name text PRIMARY KEY,seen timestamptz NOT NULL DEFAULT now());
