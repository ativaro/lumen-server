ALTER TABLE storage_targets ADD COLUMN budget_bytes bigint NOT NULL DEFAULT 107374182400 CHECK(budget_bytes>=1048576);
ALTER TABLE storage_targets ADD COLUMN reserve_bytes bigint NOT NULL DEFAULT 10737418240 CHECK(reserve_bytes>=0);
ALTER TABLE storage_targets ADD COLUMN reserve_percent integer NOT NULL DEFAULT 10 CHECK(reserve_percent BETWEEN 0 AND 90);
CREATE TABLE storage_objects (
 target_id text NOT NULL REFERENCES storage_targets(id), key text NOT NULL,
 size bigint NOT NULL CHECK(size>=0), sha256 text NOT NULL,
 header bytea, created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(target_id,key)
);
INSERT INTO storage_objects(target_id,key,size,sha256) SELECT storage_target,id::text,size,sha256 FROM files;
INSERT INTO storage_objects(target_id,key,size,sha256)
 SELECT d.backup_target,'backups/'||d.user_id||'/'||b.device_id||'/'||b.path,b.size,b.sha256
 FROM storage_backup_objects b JOIN devices d ON d.id=b.device_id ON CONFLICT DO NOTHING;
ALTER TABLE storage_classes DROP CONSTRAINT storage_classes_name_check;
ALTER TABLE storage_classes ADD CHECK(name IN ('data','app_data','backup','vault'));
-- Vault deliberately has no default until an additional destination is configured.
ALTER TABLE vault_versions ADD COLUMN storage_target text REFERENCES storage_targets(id);
ALTER TABLE vault_versions ADD COLUMN object_key text;
ALTER TABLE vault_versions ADD COLUMN size bigint;
UPDATE vault_versions SET size=octet_length(data);
ALTER TABLE vault_versions ALTER COLUMN size SET NOT NULL;
ALTER TABLE vault_versions ALTER COLUMN data DROP NOT NULL;
ALTER TABLE vault_versions ADD CHECK(size BETWEEN 12 AND 67108864);
ALTER TABLE vault_versions ADD CHECK((data IS NOT NULL AND storage_target IS NULL AND object_key IS NULL) OR (data IS NULL AND storage_target IS NOT NULL AND object_key IS NOT NULL));
ALTER TABLE shared_vault_versions ADD COLUMN storage_target text REFERENCES storage_targets(id);
ALTER TABLE shared_vault_versions ADD COLUMN object_key text;
ALTER TABLE shared_vault_versions ADD COLUMN size bigint;
UPDATE shared_vault_versions SET size=octet_length(data);
ALTER TABLE shared_vault_versions ALTER COLUMN size SET NOT NULL;
ALTER TABLE shared_vault_versions ALTER COLUMN data DROP NOT NULL;
ALTER TABLE shared_vault_versions ADD CHECK(size BETWEEN 12 AND 67108864);
ALTER TABLE shared_vault_versions ADD CHECK((data IS NOT NULL AND storage_target IS NULL AND object_key IS NULL) OR (data IS NULL AND storage_target IS NOT NULL AND object_key IS NOT NULL));
ALTER TABLE files ADD COLUMN storage_key text;
CREATE TABLE storage_gc(target_id text NOT NULL REFERENCES storage_targets(id),key text NOT NULL,created timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(target_id,key));
GRANT INSERT ON storage_gc TO lumen_app;
