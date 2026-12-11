-- Lumen Chat & Meet: a message forwarded from another chat says whose words it holds and from where:
-- {sender, chat, lumen} (`lumen`: Lumen wrote them for that person). Only an addition; no row changes.
ALTER TABLE chat_messages ADD COLUMN forwarded jsonb CHECK (jsonb_typeof(forwarded) = 'object');

-- Whose words a thing made from a message holds (285): forwarded words are the first sender's, however the
-- forwarder is the sender of the message.
CREATE OR REPLACE FUNCTION lumen_chat_taken(thing uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT 1 FROM public.chat_links l JOIN public.chat_messages m ON m.id = l.message_id
  WHERE l.kind IN ('note', 'project_task', 'inbox_task', 'event', 'memory', 'household')
   AND l.resource_id = thing AND l.how = 'made'
   AND l.added_by = public.lumen_uid() AND (m.sender_id <> l.added_by OR m.forwarded IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM public.chat_links s WHERE s.message_id = l.message_id AND s.how = 'shared'
    AND s.kind = l.kind AND s.resource_id = l.resource_id))
$$;
