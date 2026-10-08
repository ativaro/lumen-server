ALTER TABLE tasks ADD COLUMN context_sources jsonb NOT NULL DEFAULT '[]';
