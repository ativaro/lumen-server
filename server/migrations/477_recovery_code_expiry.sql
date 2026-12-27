-- A recovery code she keeps never expires (NULL). The code inside the link of `lumen-backend password-link` does.
ALTER TABLE recovery_codes ADD COLUMN expires timestamptz;
