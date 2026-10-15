CREATE TABLE drive_binding_receipts (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id),
 device_id uuid NOT NULL REFERENCES devices(id),
 fingerprint text,
 request jsonb,
 result jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE drive_binding_receipts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_drive_binding_receipts ON drive_binding_receipts FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON drive_binding_receipts TO lumen_app;

-- Read transport bookkeeping for this authenticated device without table access.
CREATE FUNCTION lumen_drive_migration_upload(key uuid, device uuid)
RETURNS TABLE(workspace_id uuid, metadata jsonb, received bigint)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT t.workspace_id,t.metadata,t.received FROM public.drive_uploads t
 JOIN public.devices d ON d.id=t.device_id
 WHERE t.id=key AND t.user_id=public.lumen_uid() AND t.device_id=device
 AND d.user_id=public.lumen_uid() AND NOT d.revoked AND 'drive'=ANY(d.capabilities)
$$;
REVOKE ALL ON FUNCTION lumen_drive_migration_upload(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_upload(uuid,uuid) TO lumen_app;

CREATE FUNCTION lumen_drive_migration_busy(target uuid, known uuid[])
RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT EXISTS(SELECT 1 FROM public.drive_uploads t
 WHERE t.workspace_id=target AND NOT t.completed AND t.id<>ALL(known)
 AND (t.metadata->>'folder') IS NULL)
 AND public.lumen_role(target) IN ('manager','editor')
$$;
REVOKE ALL ON FUNCTION lumen_drive_migration_busy(uuid,uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_busy(uuid,uuid[]) TO lumen_app;

CREATE FUNCTION lumen_drive_migration_moved(target uuid)
RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
 SELECT public.lumen_role(target) IN ('manager','editor') AND EXISTS(
 SELECT 1 FROM public.drive_binding_receipts r
 WHERE r.request->>'legacy_target'=target::text AND r.result->>'applied'='true')
$$;
REVOKE ALL ON FUNCTION lumen_drive_migration_moved(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_drive_migration_moved(uuid) TO lumen_app;
