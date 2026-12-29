-- A Wunsch without a mail, recorded by a run that had read foreign content: whom it is from is not known. Kept when
-- it is recorded, because the conversation reads on. Additive; the previous version does not use the column.
ALTER TABLE infrastructure_wishes ADD COLUMN origin_unknown boolean NOT NULL DEFAULT false;
