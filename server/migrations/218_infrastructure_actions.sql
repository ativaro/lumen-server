-- Infrastructure app: actions at a part. A part says whether it runs (`operation`), as the system
-- that carries it said so. An action (start, stop, restart) is a changing line of the approved task
-- „Steuern“ of that system; the owner's click in the browser is the yes, so such a proposal comes
-- from no run of the model (`task_id` is empty) and names the part and the action. Additive.
ALTER TABLE infrastructure_objects ADD COLUMN operation text NOT NULL DEFAULT 'unknown'
 CHECK(operation IN ('running','stopped','unknown'));
ALTER TABLE infrastructure_proposals ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE infrastructure_proposals ADD COLUMN object_id uuid REFERENCES infrastructure_objects(id) ON DELETE SET NULL;
ALTER TABLE infrastructure_proposals ADD COLUMN action text NOT NULL DEFAULT ''
 CHECK(action IN ('','start','stop','restart'));
