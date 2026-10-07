ALTER TABLE files ADD COLUMN family uuid;
ALTER TABLE files ADD COLUMN version integer NOT NULL DEFAULT 1;
ALTER TABLE files ADD COLUMN current boolean NOT NULL DEFAULT true;
WITH ranked AS (
 SELECT id,first_value(id) OVER(PARTITION BY workspace_id,name ORDER BY created,id) AS family,
 row_number() OVER(PARTITION BY workspace_id,name ORDER BY created,id) AS version,
 row_number() OVER(PARTITION BY workspace_id,name ORDER BY created DESC,id DESC)=1 AS current
 FROM files
) UPDATE files SET family=ranked.family,version=ranked.version,current=ranked.current FROM ranked WHERE files.id=ranked.id;
ALTER TABLE files ALTER COLUMN family SET NOT NULL;
CREATE UNIQUE INDEX files_current_name ON files(workspace_id,name) WHERE current;
CREATE UNIQUE INDEX files_family_version ON files(family,version);
