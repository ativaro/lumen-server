-- Older clocks must never execute an offline, stateless check as a networked command.
ALTER TABLE routines ADD COLUMN check_rule jsonb,
  ADD CONSTRAINT routine_check_rule CHECK (check_rule IS NULL OR (
    check_command = '' AND jsonb_typeof(check_rule) = 'object'
    AND jsonb_typeof(check_rule->'claim') = 'string' AND btrim(check_rule->>'claim') <> ''
    AND jsonb_typeof(check_rule->'command') = 'string' AND btrim(check_rule->>'command') <> ''
  ) IS TRUE);
