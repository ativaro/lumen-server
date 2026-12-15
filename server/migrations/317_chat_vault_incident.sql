ALTER TABLE chat_links DROP CONSTRAINT chat_links_kind_check;
ALTER TABLE chat_links ADD CONSTRAINT chat_links_kind_check CHECK (kind IN (
    'note', 'file', 'folder', 'project', 'project_task', 'inbox_task', 'event',
    'mail', 'conversation', 'recording', 'code', 'system', 'incident', 'bookmark', 'household', 'memory')
    OR (how = 'made' AND kind IN ('contact', 'mail_draft', 'vault_entry')));

-- The picker needs only system and inventory names, including inventories this person manages.
CREATE FUNCTION lumen_chat_report_systems() RETURNS TABLE(id uuid, name text, owner uuid, inventory text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT s.id, s.name, nullif(s.user_id,public.lumen_uid()), u.name
 FROM public.infrastructure_systems s JOIN public.users u ON u.id=s.user_id
 WHERE public.lumen_infrastructure_role(s.user_id) IN ('owner','manage')
 ORDER BY u.name,s.name,s.id
$$;

-- A shared incident opens in its owner's inventory. Re-evaluate membership for each reader.
CREATE FUNCTION lumen_chat_incidents(ids uuid[]) RETURNS TABLE(id uuid, card jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT i.id, jsonb_strip_nulls(jsonb_build_object('id',i.id,'title',i.title,'done',i.state='closed',
   'owner',nullif(i.user_id,public.lumen_uid())))
 FROM public.infrastructure_incidents i WHERE i.id=ANY(ids) AND public.lumen_infrastructure_role(i.user_id) IS NOT NULL
$$;
REVOKE ALL ON FUNCTION lumen_chat_report_systems(), lumen_chat_incidents(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_report_systems(), lumen_chat_incidents(uuid[]) TO lumen_app;
