CREATE TABLE photo_libraries (
 workspace_id uuid PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
 folder_id uuid,
 enabled boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1,
 CHECK (NOT enabled OR folder_id IS NOT NULL),
 FOREIGN KEY(folder_id,workspace_id) REFERENCES file_folders(id,workspace_id)
);
ALTER TABLE photo_libraries ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_libraries FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_libraries FOR ALL USING(lumen_role(workspace_id)='manager') WITH CHECK(lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE ON photo_libraries TO lumen_app;

-- Follow at most the supported 32 ancestors; unavailable folders fail closed.
CREATE FUNCTION lumen_photo_contains(workspace uuid, folder uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
 WITH RECURSIVE ancestors AS (
  SELECT id,parent_id,1 AS depth FROM file_folders
  WHERE id=folder AND workspace_id=workspace AND NOT trashed
  UNION ALL
  SELECT f.id,f.parent_id,a.depth+1 FROM file_folders f JOIN ancestors a ON f.id=a.parent_id
  WHERE f.workspace_id=workspace AND NOT f.trashed AND a.depth<32
 )
 SELECT EXISTS(SELECT 1 FROM ancestors a JOIN photo_libraries p ON p.folder_id=a.id
 WHERE p.workspace_id=workspace AND p.enabled)
$$;
