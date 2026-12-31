-- Existing source manifests keep their original audience. Local deliveries are private
-- even when their final destination is a shared library.
ALTER TABLE photo_imports ADD COLUMN parts bigint CHECK (parts>0), ADD COLUMN uploader uuid,
 ADD CONSTRAINT delivery_actor CHECK ((parts IS NULL)=(uploader IS NULL));
CREATE POLICY delivery_actor ON photo_imports AS RESTRICTIVE
 USING (uploader IS NULL OR uploader=lumen_uid());
CREATE POLICY delivery_actor ON photo_import_items AS RESTRICTIVE
 USING (EXISTS (SELECT FROM photo_imports p WHERE p.id=import_id));

CREATE TABLE photo_import_parts (
 id uuid PRIMARY KEY, import_id uuid NOT NULL REFERENCES photo_imports ON DELETE CASCADE,
 name text NOT NULL, size bigint NOT NULL, sha256 text NOT NULL, stamp jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX photo_parts ON photo_import_parts(import_id,created,id);
ALTER TABLE photo_import_parts ENABLE ROW LEVEL SECURITY;
CREATE POLICY delivery_actor ON photo_import_parts USING
 (EXISTS (SELECT FROM photo_imports p WHERE p.id=import_id AND p.uploader=lumen_uid()
   AND lumen_data_role(p.data_owner) IN ('manager','editor')));
GRANT SELECT,INSERT,UPDATE ON photo_import_parts TO lumen_app;
