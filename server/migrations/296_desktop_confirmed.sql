-- A connected desktop counts as the person for 30 days from her last confirmation (zielbild.md, decision 13): until
-- then her own key of it (`devices.seat_hash`, migration 263) marks what is sent as hers, afterwards Lumen answers as
-- before and only proposes. She confirms with one click in her browser under Geräte; connecting it is a confirmation
-- too. Connections that exist start their 30 days with this migration. The default is the one place that says how
-- long; an addition only, no stored row is rewritten.
ALTER TABLE devices ADD COLUMN confirmed_until timestamptz NOT NULL DEFAULT now() + interval '30 days';
-- Why such a task is not watched: written once, where the task is created (`task_create::mark`), as
-- `device_key_missing` (migration 265), so that the run and a refused tool can name the reason and the way out.
ALTER TABLE tasks ADD COLUMN device_confirmation_expired boolean NOT NULL DEFAULT false;
