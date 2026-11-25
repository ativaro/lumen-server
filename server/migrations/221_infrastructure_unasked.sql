-- Infrastructure app: a step that runs without asking, and how the owner hears of a check.
-- An allowance lets one exact changing line of an approved task (its note and content hash) run on
-- one system without the owner's yes, once the server sees that a proposal of Lumen for an open
-- finding asks for exactly it. Only the person grants it, from a step that already ran with a yes
-- and passed its check afterwards. It goes with its system (and with its part, if it names one).
-- A proposal that ran so is marked `unasked` and names its allowance. Each system keeps how a
-- check's findings reach its owner. Additive: no row changes.
CREATE TABLE infrastructure_allowances (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid NOT NULL REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 object_id uuid REFERENCES infrastructure_objects(id) ON DELETE CASCADE,
 proposal_id uuid REFERENCES infrastructure_proposals(id) ON DELETE SET NULL,
 note_id uuid NOT NULL,
 hash text NOT NULL CHECK(length(hash) BETWEEN 1 AND 128),
 guide text NOT NULL CHECK(length(guide) BETWEEN 1 AND 200),
 line text NOT NULL CHECK(length(line) BETWEEN 1 AND 4000),
 granted timestamptz NOT NULL DEFAULT now(),
 granted_name text NOT NULL DEFAULT '' CHECK(length(granted_name)<=200),
 UNIQUE(user_id,system_id,line)
);
ALTER TABLE infrastructure_allowances ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_allowances ON infrastructure_allowances
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_allowances TO lumen_app;

ALTER TABLE infrastructure_proposals ADD COLUMN allowance_id uuid REFERENCES infrastructure_allowances(id) ON DELETE SET NULL;
ALTER TABLE infrastructure_proposals ADD COLUMN unasked boolean NOT NULL DEFAULT false;
CREATE INDEX infrastructure_proposals_unasked ON infrastructure_proposals(created) WHERE unasked AND state='executing' AND started IS NULL;

ALTER TABLE infrastructure_systems ADD COLUMN notify text NOT NULL DEFAULT 'important' CHECK(notify IN ('important','digest','inbox'));
