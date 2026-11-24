-- Infrastructure app: plans for several systems that run one after the other after one yes carry
-- the same series (the task that proposed them and a key of that task). Additive.
ALTER TABLE infrastructure_proposals ADD COLUMN series text NOT NULL DEFAULT '' CHECK(length(series)<=80);
CREATE INDEX infrastructure_proposals_series ON infrastructure_proposals(user_id,series) WHERE series<>'';
