-- Token usage: one row per model session of the engine, with the counters the engine reported at
-- its end (input, output, reasoning, cache read and written). An own table: deleting a conversation
-- or a task never lowers the sums, and the key (account, engine session) counts a session once.
-- The app may only add and read its own rows. The month is the UTC month of the session's end.
-- `measured` is false when the engine reported no valid counters for the session.
-- Additive: new rows only. Earlier runs come once from the counters tasks already hold.
CREATE TABLE token_usage (
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 session text NOT NULL CHECK(length(session) BETWEEN 1 AND 600),
 month date NOT NULL CHECK(extract(day FROM month)=1),
 provider text NOT NULL,
 model text NOT NULL,
 measured boolean NOT NULL,
 input bigint NOT NULL CHECK(input>=0),
 output bigint NOT NULL CHECK(output>=0),
 reasoning bigint NOT NULL CHECK(reasoning>=0),
 cache_read bigint NOT NULL CHECK(cache_read>=0),
 cache_write bigint NOT NULL CHECK(cache_write>=0),
 PRIMARY KEY(user_id,session)
);
CREATE INDEX token_usage_month ON token_usage(user_id,month);
ALTER TABLE token_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_token_usage_read ON token_usage FOR SELECT USING(user_id=lumen_uid());
CREATE POLICY own_token_usage_add ON token_usage FOR INSERT WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON token_usage TO lumen_app;

-- Backfill from tasks (unchanged): observation sessions (`watch_usage`, exact engine sessions),
-- then the last exchange of native runs (`usage`, one entry per assistant message) and the learning
-- pass (`learning.usage`). Older exchanges of a task and runs without stored counters are not there.
CREATE FUNCTION pg_temp.tokens(v jsonb) RETURNS bigint LANGUAGE sql IMMUTABLE AS $$
 SELECT CASE WHEN jsonb_typeof(v)='number' AND v::text::numeric>=0
  THEN least(floor(v::text::numeric),9007199254740991)::bigint ELSE 0 END $$;
CREATE FUNCTION pg_temp.provider(m text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
 SELECT split_part(coalesce(m,''),'/',1) $$;
CREATE FUNCTION pg_temp.model(m text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
 SELECT substr(coalesce(m,''),length(split_part(coalesce(m,''),'/',1))+2) $$;

INSERT INTO token_usage
SELECT t.actor_id,s.key,date_trunc('month',t.created AT TIME ZONE 'UTC')::date,
 pg_temp.provider(coalesce(t.engine_trace->>'model',t.model)),pg_temp.model(coalesce(t.engine_trace->>'model',t.model)),
 jsonb_typeof(s.value)='object',
 pg_temp.tokens(s.value->'input'),pg_temp.tokens(s.value->'output'),pg_temp.tokens(s.value->'reasoning'),
 pg_temp.tokens(s.value->'cache_read'),pg_temp.tokens(s.value->'cache_write')
FROM tasks t CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(t.engine_trace->'watch_usage')='object' THEN t.engine_trace->'watch_usage' ELSE '{}' END) s
WHERE length(s.key) BETWEEN 1 AND 600
ON CONFLICT DO NOTHING;

INSERT INTO token_usage
SELECT t.actor_id,u.session,date_trunc('month',t.created AT TIME ZONE 'UTC')::date,
 pg_temp.provider(u.model),pg_temp.model(u.model),jsonb_array_length(u.usage)>0,
 coalesce(sum(pg_temp.tokens(m->'input')),0),coalesce(sum(pg_temp.tokens(m->'output')),0),
 coalesce(sum(pg_temp.tokens(m->'reasoning')),0),coalesce(sum(pg_temp.tokens(m->'cache'->'read')),0),
 coalesce(sum(pg_temp.tokens(m->'cache'->'write')),0)
FROM tasks t
CROSS JOIN LATERAL (VALUES
 (left(coalesce(t.engine_session,'task:'||t.id),600),coalesce(t.engine_trace->>'model',t.model),t.engine_trace->'usage'),
 ('learning:'||t.id,t.engine_trace->'learning'->>'model',t.engine_trace->'learning'->'usage')) u(session,model,usage)
LEFT JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(u.usage)='array' THEN u.usage ELSE '[]' END) m ON true
WHERE jsonb_typeof(u.usage)='array' AND length(u.session)>0
GROUP BY t.actor_id,t.id,u.session,u.model,u.usage
ON CONFLICT DO NOTHING;
