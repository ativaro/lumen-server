CREATE TABLE device_schedules (
 id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
 request jsonb NOT NULL,
 interval_minutes integer NOT NULL CHECK(interval_minutes BETWEEN 15 AND 525600),
 enabled boolean NOT NULL DEFAULT true, next_run timestamptz NOT NULL,
 last_request uuid, last_error text, updated timestamptz NOT NULL DEFAULT now()
);
