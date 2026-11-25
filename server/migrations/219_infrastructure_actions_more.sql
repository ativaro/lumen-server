-- Infrastructure app, actions round 2: restore points, deleting and making a part, several parts
-- one after the other. A part keeps the restore points Lumen made at it (name and time, newest
-- last), so „Auf Sicherungspunkt zurücksetzen“ can offer them. The action of a proposal may be
-- one of the new ones. Additive: no row changes.
ALTER TABLE infrastructure_objects ADD COLUMN restore_points jsonb NOT NULL DEFAULT '[]';
ALTER TABLE infrastructure_proposals DROP CONSTRAINT infrastructure_proposals_action_check;
ALTER TABLE infrastructure_proposals ADD CONSTRAINT infrastructure_proposals_action_check
 CHECK(action IN ('','start','stop','restart','snapshot','revert','delete','create'));
