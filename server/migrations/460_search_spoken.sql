-- The search also finds what was said in meetings (rust/src/search.rs). Under `meeting_lines_read` every line of every
-- meeting would be asked about one by one, so this reads past it and asks the same itself, as `lumen_chat_find` (294)
-- does: the account is active, the person is in the chat now, the line came after they joined. It answers places
-- (`seq`, one numbering with the messages) and nothing else; what is shown is read under row security again.
-- `patterns` are LIKE patterns that must all stand in what was said; `person` is the account that spoke. The note of a
-- gap is not something anybody said.
-- The lines are looked for chat by chat (LATERAL), and their number is written `seq + 0`, so that only the index of chat
-- and number (350) can serve. With the number's own index the planner read every line of the server once for each chat
-- of the person (300 ms for 20 chats and 50,000 lines, 15 ms this way). Only a new function.
CREATE FUNCTION lumen_meeting_find(patterns text[], person uuid, after_time timestamptz, before_time timestamptz,
    room uuid, below bigint, most int)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT x.seq FROM public.chat_members m
 JOIN public.users u ON u.id = m.user_id AND u.active
 CROSS JOIN LATERAL (
   SELECT l.seq FROM public.meeting_lines l
   WHERE l.chat_id = m.chat_id AND l.seq + 0 > m.since AND (below IS NULL OR l.seq + 0 < below)
     AND (person IS NULL OR l.user_id = person)
     AND (after_time IS NULL OR l.said >= after_time)
     AND (before_time IS NULL OR l.said < before_time)
     AND l.words ILIKE ALL (patterns) AND l.words <> '[Hier fehlt etwas]'
   ORDER BY l.seq + 0 DESC LIMIT most) x
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
 ORDER BY x.seq DESC LIMIT most
$$;
REVOKE ALL ON FUNCTION lumen_meeting_find(text[], uuid, timestamptz, timestamptz, uuid, bigint, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_meeting_find(text[], uuid, timestamptz, timestamptz, uuid, bigint, int) TO lumen_app;
