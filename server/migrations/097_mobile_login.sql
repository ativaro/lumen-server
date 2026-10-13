ALTER TABLE sessions ADD COLUMN mobile_id uuid UNIQUE;
CREATE TABLE mobile_logins (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    parent_hash text NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE,
    verifier_hash text,
    check_code text NOT NULL,
    approved boolean NOT NULL DEFAULT false,
    consumed boolean NOT NULL DEFAULT false,
    expires timestamptz NOT NULL
);
CREATE INDEX mobile_logins_expiry ON mobile_logins(expires);
