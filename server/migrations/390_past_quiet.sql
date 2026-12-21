-- What is sent past the quiet hours also passes a quiet time: such a notice carries `past_quiet` in its origin
-- (`notification_delivery::past_quiet`), and the two functions push, counter and the desktop's alerts ask (340, 353)
-- hold it back no more. Additive: the functions are replaced, their grants stay; no row changes.
CREATE OR REPLACE FUNCTION lumen_quiet_until(origin jsonb) RETURNS timestamptz LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT max((step->>'until')::timestamptz) FROM acts
  WHERE user_id=lumen_uid() AND kind='quiet' AND state='done' AND (step->>'until')::timestamptz>clock_timestamp()
   AND origin->>'past_quiet' IS NULL
   AND NOT (coalesce(origin->>'kind','')='chat' AND step->'except' ? coalesce(origin->>'id',''))
$$;

CREATE OR REPLACE FUNCTION lumen_deliverable(owner uuid, origin jsonb, due timestamptz) RETURNS timestamptz LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT greatest(due, max(least((step->>'until')::timestamptz, undone))) FROM acts
  WHERE user_id=owner AND kind='quiet' AND state IN ('done','undone')
   AND origin->>'past_quiet' IS NULL
   AND NOT (coalesce(origin->>'kind','')='chat' AND step->'except' ? coalesce(origin->>'id',''))
$$;
