-- Infrastructure app: the inventory. Every part of the environment Lumen read (a virtual machine,
-- a container, a switch, an access point, a volume, a certificate) is an object beneath the system
-- it is read through, with its kind in the vendor's own word. Areas grow from three to nine.
CREATE TABLE infrastructure_objects (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 area text NOT NULL CHECK(area IN ('compute','storage','network','services','security','backup','workplaces','environment','cloud')),
 kind text NOT NULL CHECK(length(kind) BETWEEN 1 AND 40),
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 200),
 site text NOT NULL DEFAULT '' CHECK(length(site)<=80),
 detail text NOT NULL DEFAULT '' CHECK(length(detail)<=200),
 state text NOT NULL DEFAULT 'ok' CHECK(state IN ('ok','notice','important')),
 note text NOT NULL DEFAULT '' CHECK(length(note)<=200),
 seen timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,system_id,kind,name)
);
CREATE INDEX infrastructure_objects_owner ON infrastructure_objects(user_id,area,kind,name);
ALTER TABLE infrastructure_objects ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_objects ON infrastructure_objects
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_objects TO lumen_app;

-- What was recorded as a member of a source becomes an object; nothing is lost.
INSERT INTO infrastructure_objects(id,user_id,system_id,task_id,area,kind,name,detail)
 SELECT id,user_id,system_id,task_id,area,left(member_group,40),left(title,200),left(replace(body,E'\n',' '),200)
 FROM infrastructure_findings WHERE kind='member' AND system_id IS NOT NULL AND member_group<>''
 ON CONFLICT DO NOTHING;
DELETE FROM infrastructure_findings WHERE kind='member';
ALTER TABLE infrastructure_findings DROP CONSTRAINT infrastructure_findings_kind_check;
ALTER TABLE infrastructure_findings ADD CONSTRAINT infrastructure_findings_kind_check CHECK(kind IN ('finding','fact'));
ALTER TABLE infrastructure_findings DROP COLUMN member_group;

ALTER TABLE infrastructure_findings DROP CONSTRAINT infrastructure_findings_area_check;
ALTER TABLE infrastructure_findings ADD CONSTRAINT infrastructure_findings_area_check
 CHECK(area IN ('compute','storage','network','services','security','backup','workplaces','environment','cloud'));
ALTER TABLE infrastructure_plans DROP CONSTRAINT infrastructure_plans_area_check;
ALTER TABLE infrastructure_plans ADD CONSTRAINT infrastructure_plans_area_check
 CHECK(area IN ('compute','storage','network','services','security','backup','workplaces','environment','cloud'));
