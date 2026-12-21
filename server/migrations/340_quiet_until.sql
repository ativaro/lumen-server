-- Ruhe mit Enddatum: `lumen_wake` sets it (`ruhe_durch`), the person allows it as a step of `acts` and takes it back there.
ALTER TABLE acts DROP CONSTRAINT acts_kind_check,
 ADD CONSTRAINT acts_kind_check CHECK(kind IN ('note','reminder','task','mail_sort','mail_change','project_link','project_task','project_update','file','household','quiet'));
CREATE INDEX acts_quiet ON acts(user_id) WHERE kind='quiet' AND state='done';
-- Until when a notice of this origin waits: the latest end of the quiet times the person allowed that do not let its chat
-- through; NULL if it does not wait. Push, counter and the desktop's alerts ask it.
CREATE FUNCTION lumen_quiet_until(origin jsonb) RETURNS timestamptz LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT max((step->>'until')::timestamptz) FROM acts
  WHERE user_id=lumen_uid() AND kind='quiet' AND state='done' AND (step->>'until')::timestamptz>clock_timestamp()
   AND NOT (coalesce(origin->>'kind','')='chat' AND step->'except' ? coalesce(origin->>'id',''))
$$;
REVOKE ALL ON FUNCTION lumen_quiet_until(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_quiet_until(jsonb) TO lumen_app;
