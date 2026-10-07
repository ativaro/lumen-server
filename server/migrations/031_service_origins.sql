CREATE TABLE service_origins (origin text PRIMARY KEY, approved_by uuid NOT NULL REFERENCES users(id), created timestamptz NOT NULL DEFAULT now());
-- Only the administrative backend connection can change the destination boundary.
