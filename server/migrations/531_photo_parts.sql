-- listing: what a ZIP's directory holds (names, sizes, checksums). A part sent again lists the same, whole or not and
-- whatever its file is called.
ALTER TABLE photo_import_parts ADD COLUMN processed boolean NOT NULL DEFAULT false,
 ADD COLUMN error text NOT NULL DEFAULT '', ADD COLUMN listing text;
ALTER TABLE photo_imports ADD COLUMN abandoned boolean NOT NULL DEFAULT false;
ALTER TABLE photo_import_items ADD COLUMN part uuid REFERENCES photo_import_parts,
 ADD COLUMN ordinal bigint, ADD COLUMN staged uuid, ADD COLUMN facts jsonb,
 ADD COLUMN role text, ADD COLUMN notice text NOT NULL DEFAULT '',
 -- The albums this delivery has offered a picture, and whether the picture had its own before.
 ADD COLUMN offered uuid[], ADD COLUMN kept boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX import_part_position ON photo_import_items(part,ordinal) WHERE part IS NOT NULL;
CREATE INDEX import_content ON photo_import_items(import_id,sha256,size) WHERE sha256 IS NOT NULL;
CREATE INDEX import_pending ON photo_import_items(import_id,position) WHERE state IN ('pending','failed');
CREATE INDEX import_reserved ON photo_import_items(data_owner) WHERE staged IS NOT NULL;
-- What the person chose, from every selection. Lumen knows of nothing else.
CREATE TABLE photo_import_chosen (
 import_id uuid NOT NULL REFERENCES photo_imports ON DELETE CASCADE,
 path text NOT NULL, size bigint NOT NULL, PRIMARY KEY(import_id,path,size)
);
ALTER TABLE photo_import_chosen ENABLE ROW LEVEL SECURITY;
CREATE POLICY delivery_actor ON photo_import_chosen USING
 (EXISTS (SELECT FROM photo_imports p WHERE p.id=import_id AND p.uploader=lumen_uid()
   AND lumen_data_role(p.data_owner) IN ('manager','editor')));
GRANT SELECT,INSERT ON photo_import_chosen TO lumen_app;
-- A damaged part whose bytes a whole part begins with: that is the same file, downloaded to its end.
ALTER TABLE photo_import_parts ADD COLUMN replaced boolean NOT NULL DEFAULT false;

-- A ZIP downloaded twice is "… (1).zip"; two loose files of such names are two files.
CREATE FUNCTION lumen_import_path(path text) RETURNS text LANGUAGE sql IMMUTABLE AS
 $$SELECT regexp_replace(path,' \(\d+\)(\.zip)$','\1','i')$$;
-- Chosen files that no whole part stands for. One choice may name a file with its folder, another without.
CREATE FUNCTION lumen_import_unarrived(import uuid) RETURNS TABLE(path text, size bigint) LANGUAGE sql STABLE AS
 $$SELECT min(c.path),c.size FROM photo_import_chosen c WHERE c.import_id=import AND NOT EXISTS(
   SELECT FROM photo_import_parts p WHERE p.import_id=import AND (p.error='' OR p.replaced) AND p.size=c.size
    AND regexp_replace(lumen_import_path(p.name),'^.*/','')=regexp_replace(lumen_import_path(c.path),'^.*/','')
    AND (strpos(c.path,'/')=0 OR strpos(p.name,'/')=0 OR lumen_import_path(p.name)=lumen_import_path(c.path)))
   GROUP BY lumen_import_path(c.path),c.size$$;
-- How many parts are still to come. A delivery that named no files has only the number of its first choice.
CREATE FUNCTION lumen_import_short(import uuid) RETURNS bigint LANGUAGE sql STABLE AS
 $$SELECT CASE WHEN EXISTS(SELECT FROM photo_import_chosen c WHERE c.import_id=import)
   THEN (SELECT count(*) FROM lumen_import_unarrived(import))
   ELSE greatest(0,(SELECT i.parts FROM photo_imports i WHERE i.id=import)
    -(SELECT count(DISTINCT CASE WHEN lower(p.name) LIKE '%.zip' THEN coalesce(p.listing,p.sha256) ELSE p.id::text END)
      FROM photo_import_parts p WHERE p.import_id=import AND p.error='')) END$$;
GRANT EXECUTE ON FUNCTION lumen_import_path(text), lumen_import_unarrived(uuid), lumen_import_short(uuid) TO lumen_app;
