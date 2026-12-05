-- A proposal waits seven days for the person's yes (Zielbild, Entscheidung 8), every proposal alike. Only the default
-- of new rows changes: stored proposals keep the day they were given.
ALTER TABLE proposals ALTER COLUMN expires SET DEFAULT now()+interval '7 days';
