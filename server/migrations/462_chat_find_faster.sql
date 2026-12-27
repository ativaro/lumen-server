-- The chat search answers sooner with the same results (rust/src/search.rs). Only two functions anew, each with the
-- arguments, the rights and the answer it had; the version before calls them as it did.
-- `lumen_chat_find` (294) read every message of every chat of the person to hand back the newest ones. Chat by chat
-- (LATERAL) it now goes from the newest along the index of chat and number (282) and stops at a page, so that a word
-- many messages hold is answered by the first of them. The planner takes any text filter for one that leaves a single
-- row, and then sorting one row looks as cheap as anything: so the chat is named as a range and sorting is taken away,
-- which leaves it that index, whatever the word. What was said in a recording is found as since 461.
CREATE OR REPLACE FUNCTION lumen_chat_find(words text[], person uuid, after_time timestamptz, before_time timestamptz,
    attached boolean, room uuid, below bigint, most int)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
SET enable_sort = off SET enable_incremental_sort = off AS $$
 SELECT x.seq FROM public.chat_members m
 JOIN public.users u ON u.id = m.user_id AND u.active
 CROSS JOIN LATERAL (
   SELECT c.seq FROM public.chat_messages c
   WHERE c.chat_id >= m.chat_id AND c.chat_id <= m.chat_id AND c.seq > m.since
     AND c.note IS NULL AND c.withdrawn IS NULL
     AND (below IS NULL OR c.seq < below)
     AND (person IS NULL OR c.sender_id = person)
     AND (after_time IS NULL OR c.created >= after_time)
     AND (before_time IS NULL OR c.created < before_time)
     AND (NOT attached OR c.file IS NOT NULL OR c.links > 0)
     AND (concat_ws(E'\n', c.body, c.file ->> 'name') ILIKE ALL (words)
       OR c.said <> '' AND concat_ws(E'\n', c.said, c.file ->> 'name') ILIKE ALL (words)
         AND public.lumen_chat_said(c) ->> 'text' IS NOT NULL)
   ORDER BY c.chat_id DESC, c.seq DESC LIMIT most) x
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
 ORDER BY x.seq DESC LIMIT most
$$;
-- `lumen_chat_carrying` (450) asked for every message with a file, one at a time, whether that file holds the words.
-- The files of those messages are now asked once, all together: their names, and their passages over the word index.
-- Planned for the words asked for: a plan made once for any words reads the passages file by file again.
CREATE OR REPLACE FUNCTION lumen_chat_carrying(person uuid, after_time timestamptz, before_time timestamptz, room uuid,
    above bigint, below bigint, patterns text[], words text)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
SET plan_cache_mode = force_custom_plan AS $$
 WITH carried AS MATERIALIZED (
   SELECT x.seq, x.links, CASE WHEN x.file -> 'read' = 'true' THEN (x.file ->> 'id')::uuid END AS file
   FROM public.chat_members m
   JOIN public.users u ON u.id = m.user_id AND u.active
   JOIN public.chat_messages x ON x.chat_id = m.chat_id AND x.seq > m.since
   WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
     AND x.note IS NULL AND x.withdrawn IS NULL AND (x.links > 0 OR x.file -> 'read' = 'true')
     AND x.seq > above AND (below IS NULL OR x.seq < below)
     AND (person IS NULL OR x.sender_id = person)
     AND (after_time IS NULL OR x.created >= after_time)
     AND (before_time IS NULL OR x.created < before_time)
 ), holding AS (
   SELECT f.id FROM public.files f WHERE f.id IN (SELECT file FROM carried WHERE links = 0) AND f.name ILIKE ALL (patterns)
   UNION
   SELECT s.file_id FROM public.document_sections s
   WHERE s.file_id IN (SELECT file FROM carried WHERE links = 0) AND s.search @@ plainto_tsquery('simple', words)
 )
 SELECT seq FROM carried WHERE links > 0 OR file IN (SELECT id FROM holding) ORDER BY seq DESC
$$;
