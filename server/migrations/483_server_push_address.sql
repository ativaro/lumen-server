-- Which address a phone expects in a hint. Earlier registrations use the installation.
ALTER TABLE mobile_push_tokens ADD COLUMN server_address text NOT NULL DEFAULT '';
