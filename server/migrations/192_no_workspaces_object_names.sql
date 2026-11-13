-- no-workspaces: the former workspace columns are gone since 159; only object names still carried them.
-- Renames are metadata-only: no data, rows, rights or constraint definitions change.
DO $$
DECLARE
  item record;
BEGIN
  FOR item IN SELECT * FROM (VALUES
    ('project_items', 'project_items_workspace_id_not_null', 'project_items_project_id_not_null'),
    ('project_items', 'project_items_id_workspace_id_key', 'project_items_id_project_id_key'),
    ('project_items', 'project_items_parent_id_workspace_id_fkey', 'project_items_parent_id_project_id_fkey'),
    ('project_runs', 'project_runs_workspace_id_not_null', 'project_runs_project_id_not_null'),
    ('project_runs', 'project_runs_workspace_id_request_id_key', 'project_runs_project_id_request_id_key'),
    ('project_runs', 'project_runs_item_id_workspace_id_fkey', 'project_runs_item_id_project_id_fkey')
  ) AS names(relation, old_name, new_name) LOOP
    IF EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid=('public.' || item.relation)::regclass AND conname=item.old_name) THEN
      EXECUTE format('ALTER TABLE public.%I RENAME CONSTRAINT %I TO %I', item.relation, item.old_name, item.new_name);
    END IF;
  END LOOP;
  IF to_regclass('public.project_items_workspace') IS NOT NULL THEN
    ALTER INDEX public.project_items_workspace RENAME TO project_items_project_created;
  END IF;
END $$;
