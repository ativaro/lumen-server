-- Deleting project tasks and projects for good (`rust/src/purge`). The emptied row stays, so that no reference breaks and
-- no retry makes the entry anew; the read rules hide it from every program, also an older one.
ALTER POLICY project_items_read ON project_items
 USING(purged IS NULL AND lumen_collection_role(project_id) IS NOT NULL);
ALTER POLICY collection_read ON project_collections
 USING((owner_id=lumen_uid() AND purged IS NULL) OR lumen_collection_role(id) IS NOT NULL);
-- A purged project has no role for anybody. Its data keeps its owner (`lumen_data_role`), so her conversations stay.
CREATE OR REPLACE FUNCTION lumen_collection_role(p uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN c.owner_id=lumen_uid() THEN 'manager' ELSE m.role END
 FROM project_collections c LEFT JOIN project_collection_members m ON m.project_id=c.id AND m.user_id=lumen_uid()
 JOIN users u ON u.id=lumen_uid() AND u.active WHERE c.id=p AND c.purged IS NULL
$$;

-- Nothing of one's own is put into a purged project: not by a late save, an older screen or a device. The key lock
-- waits for a deletion in progress and then sees it.
CREATE FUNCTION lumen_not_into_purged_project() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF (NEW.data_owner).project_id IS NOT NULL THEN
  PERFORM 1 FROM public.project_collections WHERE id=(NEW.data_owner).project_id AND purged IS NULL FOR KEY SHARE;
  IF NOT FOUND THEN RAISE EXCEPTION 'deleted for good' USING ERRCODE='23514'; END IF;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_not_into_purged_project() FROM PUBLIC;
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON documents FOR EACH ROW EXECUTE FUNCTION lumen_not_into_purged_project();
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON files FOR EACH ROW WHEN (NEW.purpose='user')
 EXECUTE FUNCTION lumen_not_into_purged_project();
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON file_folders FOR EACH ROW EXECUTE FUNCTION lumen_not_into_purged_project();
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON mail_accounts FOR EACH ROW EXECUTE FUNCTION lumen_not_into_purged_project();
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON calendar_accounts FOR EACH ROW EXECUTE FUNCTION lumen_not_into_purged_project();
CREATE TRIGGER not_into_purged_project BEFORE INSERT ON photo_libraries FOR EACH ROW EXECUTE FUNCTION lumen_not_into_purged_project();
