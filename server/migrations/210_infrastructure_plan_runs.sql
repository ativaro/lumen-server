-- Infrastructure app: a proposal can be a plan of several lines that run in order after one yes.
-- Every proposal has its steps; what was proposed before becomes a plan of one step. Additive.
ALTER TABLE infrastructure_proposals ADD COLUMN steps jsonb NOT NULL DEFAULT '[]';
UPDATE infrastructure_proposals SET steps=jsonb_build_array(jsonb_build_object(
 'kind','changes','command',command,'values',values,'line',line,'guide',guide,'note_id',note_id,'hash',hash,
 'state',CASE WHEN state IN ('completed','failed','uncertain') THEN state WHEN state='executing' THEN 'running' ELSE 'waiting' END,
 'detail',detail,'output',coalesce(result->>'output','')));
