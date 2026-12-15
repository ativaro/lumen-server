ALTER TABLE chat_links DROP CONSTRAINT chat_links_kind_check;
ALTER TABLE chat_links ADD CONSTRAINT chat_links_kind_check CHECK (kind IN (
    'note', 'file', 'folder', 'project', 'project_task', 'inbox_task', 'event',
    'mail', 'conversation', 'recording', 'code', 'system', 'incident', 'bookmark', 'household', 'memory')
    OR (how = 'made' AND kind IN ('contact', 'mail_draft')));

-- Preserve the origin of words copied from another person.
CREATE OR REPLACE FUNCTION lumen_chat_taken(thing uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT 1 FROM public.chat_links l JOIN public.chat_messages m ON m.id = l.message_id
  WHERE l.kind IN ('note', 'project_task', 'inbox_task', 'event', 'memory', 'household', 'contact', 'mail_draft', 'code')
   AND l.resource_id = thing AND l.how = 'made'
   AND l.added_by = public.lumen_uid() AND (m.sender_id <> l.added_by OR m.forwarded IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM public.chat_links s WHERE s.message_id = l.message_id AND s.how = 'shared'
    AND s.kind = l.kind AND s.resource_id = l.resource_id))
$$;
