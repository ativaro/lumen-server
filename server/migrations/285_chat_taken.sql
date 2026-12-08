-- What a person made from somebody else's chat message ("Daraus anlegen") holds that person's words. Their own
-- computer asks this like it asks about the Inbox (`from_mail`, rust/src/outflow.rs). Past row security, because
-- it still holds once they have left the chat; it answers about the caller's own records only. What already hung
-- on the message ('shared') was not made from it, and 'made' never creates a file or folder. No row changes.
CREATE FUNCTION lumen_chat_taken(thing uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT 1 FROM public.chat_links l JOIN public.chat_messages m ON m.id = l.message_id
  WHERE l.kind IN ('note', 'project_task', 'inbox_task', 'event') AND l.resource_id = thing AND l.how = 'made'
   AND l.added_by = public.lumen_uid() AND m.sender_id <> l.added_by
   AND NOT EXISTS (SELECT 1 FROM public.chat_links s WHERE s.message_id = l.message_id AND s.how = 'shared'
    AND s.kind = l.kind AND s.resource_id = l.resource_id))
$$;
REVOKE ALL ON FUNCTION lumen_chat_taken(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_taken(uuid) TO lumen_app;
