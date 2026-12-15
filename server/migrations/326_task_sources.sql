-- NULL keeps the existing access. Even an empty array is a closed selection.
ALTER TABLE tasks ADD COLUMN quellen jsonb,
    ADD CONSTRAINT tasks_quellen_array CHECK (jsonb_typeof(quellen) = 'array') NOT VALID;
