ALTER TABLE routines ADD COLUMN preparation jsonb NOT NULL DEFAULT '{}'::jsonb;
