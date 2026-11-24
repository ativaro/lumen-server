-- Infrastructure app, step 4: a changing command or call runs only after the owner's yes for
-- exactly that execution. Additive. No secret is stored here.
-- The level of a system: 'read' (default) or 'confirm' (changes with the owner's yes).
ALTER TABLE infrastructure_systems
 ADD COLUMN level text NOT NULL DEFAULT 'read' CHECK(level IN ('read','confirm'));

-- The emergency stop of an account: while it is on nothing changing is executed.
CREATE TABLE infrastructure_settings (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 stopped boolean NOT NULL DEFAULT false,
 changed timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE infrastructure_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_settings ON infrastructure_settings
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON infrastructure_settings TO lumen_app;

-- What Lumen proposed to change. A proposal names the approved content it was taken from (note
-- and hash), the line as the guide states it, the values and the exact line that would be sent.
-- States as for service calls: pending until the owner decides or it expires; executing once;
-- then completed, failed or uncertain. Nothing is ever executed twice.
CREATE TABLE infrastructure_proposals (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 note_id uuid NOT NULL,
 hash text NOT NULL CHECK(length(hash)=64),
 guide text NOT NULL CHECK(length(guide)<=200),
 command text NOT NULL CHECK(length(command)<=500),
 values jsonb NOT NULL DEFAULT '{}',
 line text NOT NULL CHECK(length(line)<=1000),
 reason text NOT NULL CHECK(length(reason)<=1000),
 state text NOT NULL DEFAULT 'pending'
  CHECK(state IN ('pending','executing','completed','failed','uncertain','declined','expired')),
 detail text NOT NULL DEFAULT '' CHECK(length(detail)<=500),
 decided_by uuid REFERENCES users(id),
 decided_name text NOT NULL DEFAULT '' CHECK(length(decided_name)<=200),
 decided timestamptz,
 started timestamptz,
 finished timestamptz,
 result jsonb,
 created timestamptz NOT NULL DEFAULT now(),
 expires timestamptz NOT NULL DEFAULT now()+interval '15 minutes'
);
CREATE INDEX infrastructure_proposals_owner ON infrastructure_proposals(user_id,created DESC);
-- At most one changing execution per system at a time.
CREATE UNIQUE INDEX infrastructure_proposals_running ON infrastructure_proposals(system_id) WHERE state='executing';
ALTER TABLE infrastructure_proposals ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_proposals ON infrastructure_proposals
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON infrastructure_proposals TO lumen_app;
