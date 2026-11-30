-- Vorhaben, Schritt 4: die Bilanz. When a Vorhaben ends (reached, expired, ended by the person), one
-- more run of its routine writes the Bilanz: {} none (also every Vorhaben that ended before this),
-- {"state":"due"} to be written, {"state":"writing","task":…} its run, {"state":"written","task":…,
-- "lines":[…],"figures":{…},"at":…}. The figures come from the history; the lines are the model's.
-- Its lessons are ordinary memory proposals of that run (`proposals`): nothing is learned without the
-- person's Yes. Only a new column with a default; no existing value is rewritten.
ALTER TABLE initiative_work
 ADD COLUMN balance jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(balance)='object');
