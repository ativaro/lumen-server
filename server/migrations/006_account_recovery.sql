ALTER TABLE users ADD COLUMN totp_cipher text;
ALTER TABLE users ADD COLUMN totp_pending text;
ALTER TABLE users ADD COLUMN totp_counter bigint NOT NULL DEFAULT -1;
CREATE TABLE recovery_codes(user_id uuid NOT NULL REFERENCES users(id),code_hash text PRIMARY KEY);
