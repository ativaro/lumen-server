-- A quiet time holds a notice and does not cost it its delivery: the day a push may take, and what counts as new to a
-- desktop, start where the quiet time ended. Additive: one function, and the index of the quiet times keeps those taken
-- back too; no row changes.

-- Since when a notice may be delivered: the latest end (or taking back) of a quiet time of this person that does not
-- let its chat through, in the future while one runs; `due` where none ends later.
CREATE FUNCTION lumen_deliverable(owner uuid, origin jsonb, due timestamptz) RETURNS timestamptz LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT greatest(due, max(least((step->>'until')::timestamptz, undone))) FROM acts
  WHERE user_id=owner AND kind='quiet' AND state IN ('done','undone')
   AND NOT (coalesce(origin->>'kind','')='chat' AND step->'except' ? coalesce(origin->>'id',''))
$$;
REVOKE ALL ON FUNCTION lumen_deliverable(uuid,jsonb,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_deliverable(uuid,jsonb,timestamptz) TO lumen_app;

DROP INDEX acts_quiet;
CREATE INDEX acts_quiet ON acts(user_id) WHERE kind='quiet' AND state IN ('done','undone');
