CREATE TABLE photo_albums (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 title text NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 200),
 revision integer NOT NULL DEFAULT 1, created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(id,workspace_id)
);
CREATE TABLE photo_album_items (
 album_id uuid NOT NULL, workspace_id uuid NOT NULL, family uuid NOT NULL,
 source_id uuid NOT NULL,
 PRIMARY KEY(album_id,family),
 FOREIGN KEY(album_id,workspace_id) REFERENCES photo_albums(id,workspace_id) ON DELETE CASCADE,
 FOREIGN KEY(source_id,workspace_id) REFERENCES files(id,workspace_id)
);
ALTER TABLE photo_albums ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_album_items ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_rows ON photo_albums FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_albums FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
CREATE POLICY read_rows ON photo_album_items FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY write_rows ON photo_album_items FOR ALL USING(lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE,DELETE ON photo_albums,photo_album_items TO lumen_app;
CREATE INDEX photo_albums_feed ON photo_albums(workspace_id,created DESC,id DESC);
