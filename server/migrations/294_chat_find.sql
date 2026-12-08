-- One search for all apps: finds messages in the caller's chats. Under row security every message would be asked
-- about one by one; this reads past it and asks the same itself: the account is active, the person is in the chat
-- now, the message came after they joined, it is no note of a group and not taken back. It answers places (`seq`)
-- and nothing else; what is shown of them is read under row security again (rust/src/search.rs).
-- `words` are LIKE patterns that must all stand in the words or in the name of the file. Only a new function.
CREATE FUNCTION lumen_chat_find(words text[], person uuid, after_time timestamptz, before_time timestamptz,
    attached boolean, room uuid, below bigint, most int)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT x.seq FROM public.chat_members m
 JOIN public.users u ON u.id = m.user_id AND u.active
 JOIN public.chat_messages x ON x.chat_id = m.chat_id AND x.seq > m.since
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
   AND x.note IS NULL AND x.withdrawn IS NULL
   AND (below IS NULL OR x.seq < below)
   AND (person IS NULL OR x.sender_id = person)
   AND (after_time IS NULL OR x.created >= after_time)
   AND (before_time IS NULL OR x.created < before_time)
   AND (NOT attached OR x.file IS NOT NULL OR x.links > 0)
   AND concat_ws(E'\n', x.body, x.file ->> 'name') ILIKE ALL (words)
 ORDER BY x.seq DESC LIMIT most
$$;
REVOKE ALL ON FUNCTION lumen_chat_find(text[], uuid, timestamptz, timestamptz, boolean, uuid, bigint, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_find(text[], uuid, timestamptz, timestamptz, boolean, uuid, bigint, int) TO lumen_app;
