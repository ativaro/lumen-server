-- Public-only sealing; the private key remains encrypted by the existing photo master key.
ALTER TABLE photo_locks ADD COLUMN deposit jsonb;
