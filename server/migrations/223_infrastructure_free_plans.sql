-- Infrastructure app, block 1c: a plan may hold lines that stand in no approved task. Lumen found
-- them in the vendor's documentation; the owner's one yes holds for exactly the lines shown, in
-- their order, at this system. Such a step carries "free": true and "source" (the address of a
-- page in sources), its note is nil and its hash empty. Additive: existing proposals, approved
-- tasks and allowances keep their content and stay valid.
ALTER TABLE infrastructure_proposals DROP CONSTRAINT infrastructure_proposals_hash_check;
ALTER TABLE infrastructure_proposals ADD CONSTRAINT infrastructure_proposals_hash_check
 CHECK(length(hash) IN (0,64));
-- The risk and the way back of a plan in words for the owner, and the vendor's pages it rests on.
ALTER TABLE infrastructure_proposals
 ADD COLUMN risk text NOT NULL DEFAULT '' CHECK(risk IN ('','low','medium','high')),
 ADD COLUMN rollback text NOT NULL DEFAULT '' CHECK(length(rollback)<=2000),
 ADD COLUMN sources jsonb NOT NULL DEFAULT '[]';
