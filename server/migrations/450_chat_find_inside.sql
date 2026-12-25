-- The chat search also finds what stands in the files and things messages let be read (rust/src/chat_links.rs,
-- `found`). Under row security every message of every chat would be asked about one by one, so this reads past it and
-- asks the same itself, as `lumen_chat_find` does: the account is active, the person is in the chat now, the message
-- came after they joined, it is no note of a group and not taken back. It answers the places (`seq`) of the messages
-- that refer to something, or whose own file is let be read and holds the words (in its name or a passage), newest
-- first, and nothing else: it only narrows, what of them may be looked into is decided again under row security.
-- Only a new index and two new functions.
CREATE INDEX chat_messages_carrying ON chat_messages (chat_id, seq) WHERE links > 0 OR file -> 'read' = 'true';
CREATE FUNCTION lumen_chat_carrying(person uuid, after_time timestamptz, before_time timestamptz, room uuid,
    above bigint, below bigint, patterns text[], words text)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT x.seq FROM public.chat_members m
 JOIN public.users u ON u.id = m.user_id AND u.active
 JOIN public.chat_messages x ON x.chat_id = m.chat_id AND x.seq > m.since
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
   AND x.note IS NULL AND x.withdrawn IS NULL AND (x.links > 0 OR x.file -> 'read' = 'true' AND EXISTS (
       SELECT 1 FROM public.files f WHERE f.id = (x.file ->> 'id')::uuid AND (f.name ILIKE ALL (patterns) OR EXISTS (
           SELECT 1 FROM public.document_sections s WHERE s.file_id = f.id AND s.search @@ plainto_tsquery('simple', words)))))
   AND x.seq > above AND (below IS NULL OR x.seq < below)
   AND (person IS NULL OR x.sender_id = person)
   AND (after_time IS NULL OR x.created >= after_time)
   AND (before_time IS NULL OR x.created < before_time)
 ORDER BY x.seq DESC
$$;
REVOKE ALL ON FUNCTION lumen_chat_carrying(uuid, timestamptz, timestamptz, uuid, bigint, bigint, text[], text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_carrying(uuid, timestamptz, timestamptz, uuid, bigint, bigint, text[], text) TO lumen_app;
-- Which of these files of the caller's own hold the words. Under row security every passage of every one of them would
-- be checked before its words are looked at. It only narrows: what is read is read under row security afterwards.
CREATE FUNCTION lumen_documents_holding(files uuid[], words text) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT DISTINCT s.file_id FROM public.document_sections s JOIN public.files f ON f.id = s.file_id
 WHERE s.file_id = ANY(files) AND s.search @@ plainto_tsquery('simple', words)
   AND f.data_owner = ROW(public.lumen_uid(), NULL)::public.lumen_data_owner
$$;
REVOKE ALL ON FUNCTION lumen_documents_holding(uuid[], text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_documents_holding(uuid[], text) TO lumen_app;
