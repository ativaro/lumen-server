-- Migration 157 asked for the role in every project of the installation. The row rules
-- below resolve this set once per statement, so other people's projects must cost nothing:
-- only the caller's own projects and memberships are asked. lumen_data_role still decides.
CREATE OR REPLACE FUNCTION public.lumen_data_destinations()
RETURNS TABLE(data_owner public.lumen_data_owner)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT ROW(u.id,NULL)::public.lumen_data_owner FROM public.users u
 WHERE u.id=public.lumen_uid() AND u.active
 UNION ALL
 SELECT ROW(p.owner_id,p.id)::public.lumen_data_owner FROM public.project_collections p
 WHERE p.id IN (
   SELECT o.id FROM public.project_collections o WHERE o.owner_id=public.lumen_uid()
   UNION ALL
   SELECT m.project_id FROM public.project_collection_members m WHERE m.user_id=public.lumen_uid())
   AND public.lumen_data_role(ROW(p.owner_id,p.id)::public.lumen_data_owner) IS NOT NULL
$$;

-- lumen_data_destinations returns precisely the owners with a role:
-- the active caller's personal owner and each project passing lumen_data_role.
-- The composite owner foreign keys rule out mismatched project/owner pairs.
-- Resolve these sets once per statement. An ALL policy also runs during SELECT,
-- so its USING needs the writable subset. Keep WITH CHECK and every additional
-- restriction and Drive share unchanged.
ALTER POLICY read_rows ON tasks USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())));
ALTER POLICY write_rows ON tasks USING (data_owner=ANY(ARRAY(
 SELECT owner FROM (SELECT lumen_data_destinations() AS owner) d
 WHERE lumen_data_role(owner) IN ('manager','editor')
)));
ALTER POLICY read_rows ON files USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())));
ALTER POLICY write_rows ON files USING (data_owner=ANY(ARRAY(
 SELECT owner FROM (SELECT lumen_data_destinations() AS owner) d
 WHERE lumen_data_role(owner) IN ('manager','editor')
)));
ALTER POLICY documents_read ON documents USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())));
ALTER POLICY assistant_tool_read ON assistant_tool_calls USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())));
ALTER POLICY assistant_tool_write ON assistant_tool_calls USING (actor_id=lumen_uid() AND data_owner=ANY(ARRAY(
 SELECT owner FROM (SELECT lumen_data_destinations() AS owner) d
 WHERE lumen_data_role(owner) IN ('manager','editor')
)));
