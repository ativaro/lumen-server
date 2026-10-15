-- Albums reference authorized photos without changing the original file's ACL.
ALTER TABLE photo_album_items DROP CONSTRAINT photo_album_items_album_id_workspace_id_fkey;
ALTER TABLE photo_album_items ADD CONSTRAINT photo_album_items_album_id_fkey
  FOREIGN KEY(album_id) REFERENCES photo_albums(id) ON DELETE CASCADE;
DROP POLICY read_rows ON photo_album_items;
DROP POLICY write_rows ON photo_album_items;
CREATE POLICY read_rows ON photo_album_items FOR SELECT USING (
  lumen_role(workspace_id) IS NOT NULL AND EXISTS (
    SELECT 1 FROM photo_albums a WHERE a.id=album_id));
CREATE POLICY insert_rows ON photo_album_items FOR INSERT WITH CHECK (
  lumen_role(workspace_id) IS NOT NULL AND EXISTS (
    SELECT 1 FROM photo_albums a WHERE a.id=album_id AND lumen_role(a.workspace_id) IN ('manager','editor')));
CREATE POLICY delete_rows ON photo_album_items FOR DELETE USING (
  EXISTS (SELECT 1 FROM photo_albums a WHERE a.id=album_id AND lumen_role(a.workspace_id) IN ('manager','editor')));
