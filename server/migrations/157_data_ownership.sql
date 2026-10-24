-- Additive foundation only. An owner is a value, never a selectable container.
CREATE TYPE public.lumen_data_owner AS (user_id uuid, project_id uuid);
GRANT USAGE ON TYPE public.lumen_data_owner TO lumen_app;
ALTER TABLE public.project_collections
 ADD CONSTRAINT project_collections_owner_identity UNIQUE(owner_id,id);

-- Private scheduler primitive. Never grant execution to the application role.
CREATE FUNCTION public.lumen_data_actor_role(value public.lumen_data_owner,actor uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN (value).project_id IS NULL
   THEN CASE WHEN (value).user_id=u.id THEN 'manager' END
   ELSE (SELECT CASE WHEN p.owner_id=u.id THEN 'manager' ELSE m.role END
     FROM public.project_collections p
     LEFT JOIN public.project_collection_members m ON m.project_id=p.id AND m.user_id=u.id
     WHERE p.id=(value).project_id AND p.owner_id=(value).user_id) END
 FROM public.users u WHERE u.id=actor AND u.active
$$;
REVOKE ALL ON FUNCTION public.lumen_data_actor_role(public.lumen_data_owner,uuid) FROM PUBLIC;

CREATE FUNCTION public.lumen_data_role(value public.lumen_data_owner) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT public.lumen_data_actor_role(value,public.lumen_uid())
$$;

CREATE FUNCTION public.lumen_data_members(value public.lumen_data_owner)
RETURNS TABLE(user_id uuid,role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT u.id,'manager'::text FROM public.users u
 WHERE u.id=(value).user_id AND public.lumen_data_role(value) IS NOT NULL
 UNION ALL
 SELECT u.id,m.role FROM public.project_collection_members m
 JOIN public.users u ON u.id=m.user_id
 WHERE m.project_id=(value).project_id AND m.user_id<>(value).user_id
   AND public.lumen_data_role(value) IS NOT NULL
$$;

CREATE FUNCTION public.lumen_data_destinations()
RETURNS TABLE(data_owner public.lumen_data_owner)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT ROW(u.id,NULL)::public.lumen_data_owner FROM public.users u
 WHERE u.id=public.lumen_uid() AND u.active
 UNION ALL
 SELECT ROW(p.owner_id,p.id)::public.lumen_data_owner FROM public.project_collections p
 WHERE public.lumen_data_role(ROW(p.owner_id,p.id)::public.lumen_data_owner) IS NOT NULL
$$;

CREATE FUNCTION public.lumen_data_key(value public.lumen_data_owner) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path=pg_catalog,pg_temp AS $$
 SELECT (value).user_id::text || CASE WHEN (value).project_id IS NULL THEN ''
   ELSE '/' || (value).project_id::text END
$$;

-- Hold the actual account/project/member rows across effects and publication.
CREATE FUNCTION public.lumen_lock_data_owner(value public.lumen_data_owner,writable boolean DEFAULT false)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM 1 FROM public.users WHERE id=public.lumen_uid() AND active FOR SHARE;
 IF NOT FOUND OR (value).user_id IS NULL THEN
  RAISE EXCEPTION 'data owner unavailable' USING ERRCODE='42501';
 END IF;
 IF (value).project_id IS NULL THEN
  IF (value).user_id IS DISTINCT FROM public.lumen_uid() THEN
   RAISE EXCEPTION 'personal data owner unavailable' USING ERRCODE='42501';
  END IF;
 ELSE
  PERFORM 1 FROM public.project_collections
   WHERE id=(value).project_id AND owner_id=(value).user_id FOR SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'project owner changed' USING ERRCODE='42501'; END IF;
  IF (value).user_id IS DISTINCT FROM public.lumen_uid() THEN
   PERFORM 1 FROM public.project_collection_members
    WHERE project_id=(value).project_id AND user_id=public.lumen_uid()
     AND (NOT writable OR role IN ('manager','editor')) FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'project permission revoked' USING ERRCODE='42501'; END IF;
  END IF;
 END IF;
END $$;

REVOKE ALL ON FUNCTION public.lumen_data_role(public.lumen_data_owner),
 public.lumen_data_members(public.lumen_data_owner),public.lumen_data_destinations(),
 public.lumen_data_key(public.lumen_data_owner),public.lumen_lock_data_owner(public.lumen_data_owner,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lumen_data_role(public.lumen_data_owner),
 public.lumen_data_members(public.lumen_data_owner),public.lumen_data_destinations(),
 public.lumen_data_key(public.lumen_data_owner),public.lumen_lock_data_owner(public.lumen_data_owner,boolean) TO lumen_app;
