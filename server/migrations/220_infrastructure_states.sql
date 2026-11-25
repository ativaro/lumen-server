-- Infrastructure app: three states instead of one. A system and each part beneath it has a state
-- for stability, performance and security: ok, notice, important or unknown, with one sentence and
-- the readings it rests on, as Lumen graded it by the owner's standard. Every finding belongs to one
-- of the three (`aspect`) and may name the part it is about. A finding may be ok or unknown too.
-- Each system keeps its standard (one sentence per state in the owner's words; empty means the
-- app's default), the product Lumen recognised and the outcome of the latest access check. A check
-- may be about one system. A proposal may name the finding it fixes. Additive: no row changes;
-- findings recorded before have no aspect, and the inventory's former single state stays unused.
CREATE TABLE infrastructure_states (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 object_id uuid REFERENCES infrastructure_objects(id) ON DELETE CASCADE,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 aspect text NOT NULL CHECK(aspect IN ('stability','performance','security')),
 grade text NOT NULL CHECK(grade IN ('ok','notice','important','unknown')),
 summary text NOT NULL DEFAULT '' CHECK(length(summary)<=300),
 readings jsonb NOT NULL DEFAULT '[]',
 created timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX infrastructure_states_system ON infrastructure_states(user_id,system_id,aspect) WHERE object_id IS NULL;
CREATE UNIQUE INDEX infrastructure_states_part ON infrastructure_states(user_id,object_id,aspect) WHERE object_id IS NOT NULL;
ALTER TABLE infrastructure_states ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_states ON infrastructure_states
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_states TO lumen_app;

ALTER TABLE infrastructure_findings ADD COLUMN aspect text CHECK(aspect IN ('stability','performance','security'));
ALTER TABLE infrastructure_findings ADD COLUMN object_id uuid REFERENCES infrastructure_objects(id) ON DELETE CASCADE;
ALTER TABLE infrastructure_findings DROP CONSTRAINT infrastructure_findings_severity_check;
ALTER TABLE infrastructure_findings ADD CONSTRAINT infrastructure_findings_severity_check
 CHECK(severity IN ('info','ok','notice','important','unknown'));

ALTER TABLE infrastructure_systems ADD COLUMN standard jsonb NOT NULL DEFAULT '{}';
ALTER TABLE infrastructure_systems ADD COLUMN product text NOT NULL DEFAULT '' CHECK(length(product)<=120);
ALTER TABLE infrastructure_systems ADD COLUMN access_check jsonb;

ALTER TABLE infrastructure_tasks ADD COLUMN system_id uuid;

ALTER TABLE infrastructure_proposals ADD COLUMN finding_id uuid REFERENCES infrastructure_findings(id) ON DELETE SET NULL;
